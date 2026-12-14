/* Everything is a file descriptor: the same read, write, poll, dup and close
   on a file, a pipe, a pair of sockets, an event counter, a timer, a device
   and a file of the system's own. Exits with the number of the first check
   that failed (0 when all hold). Harmless: one small file in the working
   directory, removed again, and nothing leaves the process. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>
#ifdef __linux__
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/timerfd.h>
#endif

#define CHECK(n, holds)                                                        \
  if (!(holds))                                                                \
    return n

static int pair[2];

static void *late_writer(void *unused) {
  (void)unused;
  /* Give the reader time to find the pipe empty and wait. */
  for (volatile int i = 0; i < 20000; i++) {
  }
  write(pair[1], "late", 4);
  return NULL;
}

static int files(void) {
  char text[16] = {0};
  struct stat about;
  int file = open("ouro-fixture.txt", O_RDWR | O_CREAT | O_TRUNC, 0600);
  CHECK(10, file >= 3);
  CHECK(11, write(file, "hello world", 11) == 11);
  CHECK(12, lseek(file, 6, SEEK_SET) == 6 && read(file, text, 5) == 5
            && memcmp(text, "world", 5) == 0);
  CHECK(13, fstat(file, &about) == 0 && S_ISREG(about.st_mode) && about.st_size == 11);
  /* A second number for the same open file shares its place. */
  int twin = dup(file);
  CHECK(14, twin > file && lseek(twin, 0, SEEK_SET) == 0 && read(file, text, 5) == 5
            && memcmp(text, "hello", 5) == 0);
  /* Opened again it is another open file with a place of its own, and the same bytes. */
  int again = open("ouro-fixture.txt", O_RDONLY);
  CHECK(15, again > twin && read(again, text, 5) == 5 && memcmp(text, "hello", 5) == 0);
  CHECK(16, close(file) == 0 && close(file) == -1 && errno == EBADF);
  CHECK(17, read(twin, text, 1) == 1 && text[0] == ' ');
  /* The lowest free number is the one given. */
  CHECK(18, open("/dev/null", O_WRONLY) == file && write(file, "x", 1) == 1);
  CHECK(19, open("/no/such/file", O_RDONLY) == -1 && errno == ENOENT);
  CHECK(20, dup2(twin, 40) == 40 && fcntl(twin, F_DUPFD, 50) == 50 && close(40) == 0);
  CHECK(21, isatty(1) && !isatty(twin) && fstat(1, &about) == 0 && S_ISCHR(about.st_mode));
  close(twin), close(again), close(50), close(file);
  unlink("ouro-fixture.txt");
  return 0;
}

static int streams(void) {
  char text[16] = {0};
  struct stat about;
  struct pollfd watched[2];
  int both[2];
  pthread_t writer;

  CHECK(30, pipe(pair) == 0 && fstat(pair[0], &about) == 0 && S_ISFIFO(about.st_mode));
  watched[0] = (struct pollfd){pair[0], POLLIN, 0};
  watched[1] = (struct pollfd){pair[1], POLLOUT, 0};
  /* An empty pipe can be written and not read. */
  CHECK(31, poll(watched, 2, 0) == 1 && watched[0].revents == 0 && watched[1].revents == POLLOUT);
  CHECK(32, write(pair[1], "abc", 3) == 3 && poll(watched, 1, 0) == 1
            && watched[0].revents == POLLIN);
  CHECK(33, read(pair[0], text, 16) == 3 && memcmp(text, "abc", 3) == 0);
  /* A read of an empty pipe waits for whoever writes. */
  CHECK(34, pthread_create(&writer, NULL, late_writer, NULL) == 0);
  CHECK(35, read(pair[0], text, 16) == 4 && memcmp(text, "late", 4) == 0);
  pthread_join(writer, NULL);
  /* With every writer gone a read says the end has come, and poll says so too. */
  CHECK(36, close(pair[1]) == 0 && read(pair[0], text, 16) == 0);
  CHECK(37, poll(watched, 1, 0) == 1 && watched[0].revents & POLLHUP);
  close(pair[0]);
  /* A pair of sockets is two streams, one each way; a closed end breaks the other. */
  CHECK(38, socketpair(AF_UNIX, SOCK_STREAM, 0, both) == 0
            && fstat(both[0], &about) == 0 && S_ISSOCK(about.st_mode));
  CHECK(39, send(both[0], "ping", 4, 0) == 4 && recv(both[1], text, 16, 0) == 4
            && memcmp(text, "ping", 4) == 0);
  CHECK(40, write(both[1], "pong", 4) == 4 && read(both[0], text, 16) == 4
            && memcmp(text, "pong", 4) == 0);
  CHECK(41, fcntl(both[0], F_SETFL, O_NONBLOCK) == 0 && read(both[0], text, 16) == -1
            && errno == EAGAIN);
  CHECK(42, close(both[1]) == 0 && write(both[0], "x", 1) == -1 && errno == EPIPE);
  close(both[0]);
  return 0;
}

#ifdef __linux__
static int linux_only(void) {
  char text[64] = {0};
  unsigned long long count = 0;
  struct epoll_event event = {.events = EPOLLIN}, seen[4];
  struct itimerspec soon = {.it_value = {0, 5000000}};

  int counter = eventfd(2, 0);
  CHECK(50, counter >= 0 && read(counter, &count, 8) == 8 && count == 2);
  count = 5;
  CHECK(51, write(counter, &count, 8) == 8 && write(counter, &count, 8) == 8);
  int set = epoll_create1(0);
  event.data.u64 = 0x1122334455667788ull;
  CHECK(52, set >= 0 && epoll_ctl(set, EPOLL_CTL_ADD, counter, &event) == 0
            && epoll_ctl(set, EPOLL_CTL_ADD, counter, &event) == -1 && errno == EEXIST);
  CHECK(53, epoll_wait(set, seen, 4, 0) == 1 && seen[0].events == EPOLLIN
            && seen[0].data.u64 == 0x1122334455667788ull);
  CHECK(54, read(counter, &count, 8) == 8 && count == 10 && epoll_wait(set, seen, 4, 0) == 0);
  /* A timer is a descriptor too: it is read when its time has come. */
  int timer = timerfd_create(CLOCK_MONOTONIC, 0);
  CHECK(55, timer >= 0 && timerfd_settime(timer, 0, &soon, NULL) == 0);
  event.data.u64 = 7;
  CHECK(56, epoll_ctl(set, EPOLL_CTL_ADD, timer, &event) == 0
            && epoll_wait(set, seen, 4, 1000) == 1 && seen[0].data.u64 == 7);
  CHECK(57, read(timer, &count, 8) == 8 && count == 1);
  /* What the system says of the process is read like any file. */
  int status = open("/proc/self/status", O_RDONLY);
  CHECK(58, status >= 0 && read(status, text, 63) > 0 && strstr(text, "Name:") == text);
  close(status), close(timer), close(set), close(counter);
  return 0;
}
#endif

int main(void) {
  int failed;
  if ((failed = files()) || (failed = streams()))
    return failed;
#ifdef __linux__
  if ((failed = linux_only()))
    return failed;
#endif
  return 0;
}
