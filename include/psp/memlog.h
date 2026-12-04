#ifndef RECVX_MEMLOG_H
#define RECVX_MEMLOG_H

#include <stddef.h>

/* Memory and room logger: data/../memory.log beside boot.log.

   Each line is "<seconds> <event> key=value ...", with memory in KiB:
     heap_used/heap_size/heap_peak  libc heap in use / taken from the system /
                                    most ever taken (allocation-exact high-water)
     kfree/klargest                 kernel user memory free / largest block left
                                    outside the heap (the 4 MiB reserve, stacks,
                                    firmware modules)
     arena_used/arena_free          original engine arena (12 MiB)
   Events: boot, ready, room_begin, room_end, movie_begin, movie_end, sample
   (every 10 s), low_memory, stop, exit. Lines are buffered in memory and
   written at room changes, movies, faults and exit, so gameplay never waits on
   the memory stick except when the buffer fills. Main thread only.
   tools/memlog_report.py summarizes the file. */

typedef struct RecvxMemlogArena {
    size_t used, free;
} RecvxMemlogArena;

void recvxMemlogInit(const char *directory);
void recvxMemlogSetArenaProbe(RecvxMemlogArena (*probe)(void));
/* Call once per presented frame; samples cheaply, logs every 10 s. */
void recvxMemlogFrame(void);
void recvxMemlogEvent(const char *event, const char *format, ...)
    __attribute__((format(printf, 2, 3)));
void recvxMemlogRoomBegin(unsigned int stage, unsigned int room, unsigned int room_case,
                          size_t source_bytes);
void recvxMemlogRoomEnd(void);
void recvxMemlogMovieBegin(const char *path, int result);
void recvxMemlogMovieEnd(void);
void recvxMemlogFlush(void);
/* Copy of text with spaces and '=' replaced, for use as one value. */
const char *recvxMemlogWord(const char *text);

#endif
