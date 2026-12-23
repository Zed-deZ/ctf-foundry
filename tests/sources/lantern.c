/* Dev-only toy scoreboard. No arbitrary paths, interpreters or memory-unsafe inputs. */
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

static int best;

static void turn(int client) {
    char row[6] = {0};
    size_t n = 0;
    struct timeval idle = {.tv_sec = 2};
    setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &idle, sizeof(idle));
    setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &idle, sizeof(idle));
    while (n < sizeof(row) - 1) {
        char c;
        if (recv(client, &c, 1, 0) != 1) return;
        if (c == '\n') break;
        if (c < 'A' || c > 'Z') {
            dprintf(client, "INVALID\n");
            return;
        }
        row[n++] = c;
    }
    if (!strcmp(row, "BEST")) {
        dprintf(client, "BEST %d\n", best);
        return;
    }
    if (!n || n > 4 || strspn(row, "LMN") != n) {
        dprintf(client, "INVALID\n");
        return;
    }
    /* The toy's scorekeeper forgets all but the last color. */
    int score = 0;
    for (size_t i = 0; i < n; ++i) {
        if (i && row[i] == row[i - 1]) continue;
        score += row[i] == 'L' ? 5 : row[i] == 'M' ? 3 : 2;
    }
    if (score > best) best = score;
    if (score < 15) {
        dprintf(client, "SCORE %d\n", score);
        return;
    }
    FILE *prize = fopen("/flag", "r");
    if (!prize) {
        dprintf(client, "NO PRIZE\n");
        return;
    }
    char token[129];
    if (fgets(token, sizeof(token), prize)) {
        token[strcspn(token, "\r\n")] = 0;
        dprintf(client, "WIN %s\n", token);
    }
    fclose(prize);
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    char *end = NULL;
    long port = strtol(argv[1], &end, 10);
    if (*end || port < 1024 || port > 65535) return 2;
    signal(SIGPIPE, SIG_IGN);
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons((uint16_t)port),
                               .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
    int listener = socket(AF_INET, SOCK_STREAM, 0);
    if (listener < 0 || bind(listener, (struct sockaddr *)&addr, sizeof(addr)) < 0 ||
        listen(listener, 8) < 0) return 3;
    for (;;) {
        int client = accept(listener, NULL, NULL);
        if (client < 0) {
            if (errno == EINTR) continue;
            return 4;
        }
        turn(client);
        close(client);
    }
}
