/* Host test builds use strict C11; clock_gettime needs POSIX. */
#if !defined(__psp__) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "psp/memlog.h"

#include <malloc.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define BUFFER_BYTES 16384u
#define FLUSH_AT (BUFFER_BYTES * 3u / 4u)
#define LINE_BYTES 512u
#define ROTATE_BYTES (1024L * 1024L)
#define SAMPLE_FRAMES 30u   /* probe minima/peaks about once a second */
#define LOG_FRAMES 300u     /* write a sample line about every 10 s at 30 FPS */
#define LOW_LARGEST_KB 512u /* first time the reserve's largest block drops below this */

/* ---- platform ---------------------------------------------------------- */
#ifdef __psp__
#include <pspiofilemgr.h>
#include <pspkernel.h>
#include <pspsysmem.h>

extern char _ftext[], _fdata[], _edata[], __bss_start[], _end[];
extern int sce_newlib_heap_kb_size __attribute__((weak));
extern int sce_newlib_heap_threshold_kb_size __attribute__((weak));
/* newlib keeps the exact sbrk high-water here (mallinfo leaves usmblks 0). */
extern unsigned long __malloc_max_sbrked_mem __attribute__((weak));

static uint32_t now_ms(void) { return (uint32_t)(sceKernelGetSystemTimeWide() / 1000u); }
static size_t kernel_free(void) { return sceKernelTotalFreeMemSize(); }
static size_t kernel_largest(void) { return sceKernelMaxFreeMemSize(); }
static size_t library_peak(void) { return &__malloc_max_sbrked_mem ? __malloc_max_sbrked_mem : 0; }

static int append_bytes(const char *path, const char *data, size_t size)
{
    SceUID file = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_APPEND, 0777);
    int written;
    if (file < 0) return -1;
    written = sceIoWrite(file, data, size);
    sceIoClose(file);
    return written == (int)size ? 0 : -1;
}

static long file_size(const char *path)
{
    SceIoStat stat;
    memset(&stat, 0, sizeof(stat));
    return sceIoGetstat(path, &stat) < 0 ? -1 : (long)stat.st_size;
}

static void rotate(const char *from, const char *to)
{
    sceIoRemove(to);
    sceIoRename(from, to);
}

static void program_sizes(size_t *text, size_t *data, size_t *bss, int *heap_kb, int *threshold_kb)
{
    *text = (size_t)(_fdata - _ftext);
    *data = (size_t)(_edata - _fdata);
    *bss = (size_t)(_end - __bss_start);
    *heap_kb = &sce_newlib_heap_kb_size ? sce_newlib_heap_kb_size : 0;
    *threshold_kb = &sce_newlib_heap_threshold_kb_size ? sce_newlib_heap_threshold_kb_size : 0;
}
#else /* host build for tests */
#include <time.h>

static uint32_t now_ms(void)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint32_t)(now.tv_sec * 1000u + now.tv_nsec / 1000000u);
}
static size_t kernel_free(void) { return 0; }
static size_t kernel_largest(void) { return 0; }
static size_t library_peak(void) { return 0; }

static int append_bytes(const char *path, const char *data, size_t size)
{
    FILE *file = fopen(path, "ab");
    size_t written;
    if (!file) return -1;
    written = fwrite(data, 1, size, file);
    return (fclose(file) == 0 && written == size) ? 0 : -1;
}

static long file_size(const char *path)
{
    FILE *file = fopen(path, "rb");
    long size;
    if (!file) return -1;
    size = fseek(file, 0, SEEK_END) == 0 ? ftell(file) : -1;
    fclose(file);
    return size;
}

static void rotate(const char *from, const char *to)
{
    remove(to);
    rename(from, to);
}

static void program_sizes(size_t *text, size_t *data, size_t *bss, int *heap_kb, int *threshold_kb)
{
    *text = *data = *bss = 0;
    *heap_kb = *threshold_kb = 0;
}
#endif

static void heap_info(size_t *used, size_t *size)
{
#if defined(__GLIBC__) && (__GLIBC__ > 2 || (__GLIBC__ == 2 && __GLIBC_MINOR__ >= 33))
    struct mallinfo2 info = mallinfo2();
#else
    struct mallinfo info = mallinfo();
#endif
    *used = (size_t)info.uordblks;
    *size = (size_t)info.arena;
#ifdef __GLIBC__
    /* glibc serves large blocks with mmap outside the arena; PSP newlib never does. */
    *used += (size_t)info.hblkhd;
    *size += (size_t)info.hblkhd;
#endif
}

/* ---- state ------------------------------------------------------------- */
static struct {
    int ready;
    char path[512];
    char buffer[BUFFER_BYTES];
    size_t length;
    uint32_t started_ms, frames, room_started_ms;
    int room_loading, low_reported;
    char room[16], word[64];
    RecvxMemlogArena (*arena_probe)(void);
    size_t heap_peak, arena_peak, kfree_min, klargest_min;
    unsigned int write_errors, dropped_lines;
} state;

static unsigned int kib(size_t bytes) { return (unsigned int)((bytes + 1023u) / 1024u); }

/* Update running minima/peaks; returns the current snapshot values. */
static void probe(size_t *heap_used, size_t *heap_size, size_t *kfree, size_t *klargest,
                  RecvxMemlogArena *arena)
{
    size_t peak;
    heap_info(heap_used, heap_size);
    *kfree = kernel_free();
    *klargest = kernel_largest();
    *arena = state.arena_probe ? state.arena_probe() : (RecvxMemlogArena){0, 0};
    peak = library_peak();
    if (peak > state.heap_peak) state.heap_peak = peak;
    if (*heap_size > state.heap_peak) state.heap_peak = *heap_size;
    if (arena->used > state.arena_peak) state.arena_peak = arena->used;
    if (*kfree && (!state.kfree_min || *kfree < state.kfree_min)) state.kfree_min = *kfree;
    if (*klargest && (!state.klargest_min || *klargest < state.klargest_min)) state.klargest_min = *klargest;
}

void recvxMemlogFlush(void)
{
    if (!state.ready || !state.length) return;
    if (append_bytes(state.path, state.buffer, state.length)) ++state.write_errors;
    state.length = 0;
}

static void emit(const char *event, const char *fields)
{
    char line[LINE_BYTES];
    size_t heap_used, heap_size, kfree, klargest;
    RecvxMemlogArena arena;
    unsigned int elapsed;
    int length;
    if (!state.ready) return;
    probe(&heap_used, &heap_size, &kfree, &klargest, &arena);
    elapsed = (unsigned int)(now_ms() - state.started_ms);
    length = snprintf(line, sizeof(line),
        "%u.%03u %s frame=%u room=%s heap_used=%u heap_size=%u heap_peak=%u kfree=%u klargest=%u "
        "arena_used=%u arena_free=%u%s%s\n",
        elapsed / 1000u, elapsed % 1000u, event, (unsigned int)state.frames, state.room,
        kib(heap_used), kib(heap_size), kib(state.heap_peak), kib(kfree), kib(klargest),
        kib(arena.used), kib(arena.free), fields && fields[0] ? " " : "", fields ? fields : "");
    if (length < 0) return;
    if ((size_t)length >= sizeof(line)) {  /* keep the line well formed */
        length = (int)sizeof(line) - 1;
        line[length - 1] = '\n';
    }
    if (state.length + (size_t)length > sizeof(state.buffer)) recvxMemlogFlush();
    if (state.length + (size_t)length > sizeof(state.buffer)) { ++state.dropped_lines; return; }
    memcpy(state.buffer + state.length, line, (size_t)length);
    state.length += (size_t)length;
    if (state.length >= FLUSH_AT) recvxMemlogFlush();
}

const char *recvxMemlogWord(const char *text)
{
    size_t i = 0;
    if (!text || !text[0]) text = "-";
    for (; text[i] && i + 1 < sizeof(state.word); ++i) {
        char c = text[i];
        state.word[i] = (c == ' ' || c == '\t' || c == '\n' || c == '\r' || c == '=') ? '_' : c;
    }
    state.word[i] = 0;
    return state.word;
}

void recvxMemlogEvent(const char *event, const char *format, ...)
{
    char fields[LINE_BYTES / 2];
    fields[0] = 0;
    if (format) {
        va_list args;
        va_start(args, format);
        vsnprintf(fields, sizeof(fields), format, args);
        va_end(args);
    }
    emit(event, fields);
}

void recvxMemlogInit(const char *directory)
{
    char old_path[sizeof(state.path) + 8];
    size_t text, data, bss;
    int heap_kb, threshold_kb;
    memset(&state, 0, sizeof(state));
    if (!directory) return;
    if (snprintf(state.path, sizeof(state.path), "%s/../memory.log", directory) >= (int)sizeof(state.path))
        return;
    snprintf(old_path, sizeof(old_path), "%s/../memory.old.log", directory);
    if (file_size(state.path) > ROTATE_BYTES) rotate(state.path, old_path);
    strcpy(state.room, "-");
    state.started_ms = now_ms();
    state.ready = 1;
    program_sizes(&text, &data, &bss, &heap_kb, &threshold_kb);
    recvxMemlogEvent("boot", "build=%s text=%u data=%u bss=%u heap_setting_kb=%d threshold_kb=%d",
        recvxMemlogWord(__DATE__ "_" __TIME__), kib(text), kib(data), kib(bss), heap_kb, threshold_kb);
    recvxMemlogFlush();
}

void recvxMemlogSetArenaProbe(RecvxMemlogArena (*arena_probe)(void))
{
    state.arena_probe = arena_probe;
}

void recvxMemlogFrame(void)
{
    if (!state.ready) return;
    ++state.frames;
    if (state.frames % LOG_FRAMES == 0) {
        recvxMemlogEvent("sample", "kfree_min=%u klargest_min=%u arena_peak=%u",
            kib(state.kfree_min), kib(state.klargest_min), kib(state.arena_peak));
    } else if (state.frames % SAMPLE_FRAMES == 0) {
        size_t heap_used, heap_size, kfree, klargest;
        RecvxMemlogArena arena;
        probe(&heap_used, &heap_size, &kfree, &klargest, &arena);
    }
    if (!state.low_reported && state.klargest_min && kib(state.klargest_min) < LOW_LARGEST_KB) {
        state.low_reported = 1;
        recvxMemlogEvent("low_memory", "klargest_min=%u", kib(state.klargest_min));
        recvxMemlogFlush();
    }
}

void recvxMemlogRoomBegin(unsigned int stage, unsigned int room, unsigned int room_case,
                          size_t source_bytes)
{
    if (!state.ready) return;
    snprintf(state.room, sizeof(state.room), "RM_%1u%02u%1u", stage % 10u, room % 100u, room_case % 10u);
    state.room_started_ms = now_ms();
    state.room_loading = 1;
    recvxMemlogEvent("room_begin", "source=%u", kib(source_bytes));
    recvxMemlogFlush();  /* survive a crash during the load */
}

void recvxMemlogRoomEnd(void)
{
    if (!state.ready) return;
    recvxMemlogEvent("room_end", "load_ms=%u arena_peak=%u",
        state.room_loading ? (unsigned int)(now_ms() - state.room_started_ms) : 0u, kib(state.arena_peak));
    state.room_loading = 0;
    recvxMemlogFlush();
}

void recvxMemlogMovieBegin(const char *path, int result)
{
    const char *name = path ? strrchr(path, '/') : NULL;
    if (!state.ready) return;
    recvxMemlogEvent("movie_begin", "movie=%s result=%d", recvxMemlogWord(name ? name + 1 : path), result);
    recvxMemlogFlush();
}

void recvxMemlogMovieEnd(void)
{
    if (!state.ready) return;
    recvxMemlogEvent("movie_end", NULL);
    recvxMemlogFlush();
}
