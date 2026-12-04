/* Drives src/psp/memlog.c on the host through a short fake session. */
#include <stdlib.h>
#include <string.h>
#include "psp/memlog.h"

static size_t arena_used;
/* Volatile so the compiler keeps the test allocations. */
void *volatile kept[3];
static RecvxMemlogArena arena_probe(void)
{
    RecvxMemlogArena arena = {arena_used, 12u * 1024u * 1024u - arena_used};
    return arena;
}

int main(int argc, char **argv)
{
    void *volatile *blocks = kept;
    unsigned int frame;
    if (argc != 2) return 2;
    recvxMemlogInit(argv[1]);                       /* writes <dir>/../memory.log */
    recvxMemlogSetArenaProbe(arena_probe);
    recvxMemlogEvent("ready", "arena_setting=%u", 12u * 1024u);
    recvxMemlogMovieBegin("data/movies/MV_000 intro.pmf", 0);
    recvxMemlogMovieEnd();

    recvxMemlogRoomBegin(1, 1, 0, 300u * 1024u);    /* RM_1010 */
    blocks[0] = malloc(2u * 1024u * 1024u);
    memset(blocks[0], 1, 2u * 1024u * 1024u);
    arena_used = 3u * 1024u * 1024u;
    recvxMemlogEvent("room_set", "rdx=%u", 4096u);
    recvxMemlogRoomEnd();
    for (frame = 0; frame < 650; ++frame) recvxMemlogFrame();  /* two sample lines */

    recvxMemlogRoomBegin(1, 2, 3, 500u * 1024u);    /* RM_1023 */
    free(blocks[0]);
    blocks[1] = malloc(3u * 1024u * 1024u);
    memset(blocks[1], 2, 3u * 1024u * 1024u);
    arena_used = 5u * 1024u * 1024u;
    recvxMemlogEvent("room_set", "rdx=%u", 6144u);
    recvxMemlogRoomEnd();

    recvxMemlogRoomBegin(1, 1, 0, 300u * 1024u);    /* back to RM_1010 */
    blocks[2] = malloc(1024);
    recvxMemlogRoomEnd();
    recvxMemlogEvent("stop", "service=%s", recvxMemlogWord("invalid room = test fault"));
    recvxMemlogEvent("exit", "fault=yes");
    recvxMemlogFlush();
    free(blocks[1]); free(blocks[2]);
    return 0;
}
