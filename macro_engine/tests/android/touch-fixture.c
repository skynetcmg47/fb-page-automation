#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int setup_axis(int device, int code, int minimum, int maximum) {
    struct uinput_abs_setup axis;
    memset(&axis, 0, sizeof(axis));
    axis.code = (uint16_t)code;
    axis.absinfo.minimum = minimum;
    axis.absinfo.maximum = maximum;
    return ioctl(device, UI_SET_ABSBIT, code) < 0 || ioctl(device, UI_ABS_SETUP, &axis) < 0 ? -1 : 0;
}

static double clock_ms(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return now.tv_sec * 1000.0 + now.tv_nsec / 1000000.0;
}

int main(void) {
    int device = open("/dev/uinput", O_WRONLY | O_CLOEXEC);
    if (device < 0) { perror("Cannot open test uinput"); return 1; }
    if (ioctl(device, UI_SET_EVBIT, EV_ABS) < 0 || ioctl(device, UI_SET_EVBIT, EV_KEY) < 0 ||
        ioctl(device, UI_SET_KEYBIT, BTN_TOUCH) < 0 || ioctl(device, UI_SET_KEYBIT, BTN_TOOL_FINGER) < 0 ||
        ioctl(device, UI_SET_PROPBIT, INPUT_PROP_DIRECT) < 0 ||
        setup_axis(device, ABS_MT_SLOT, 0, 9) < 0 || setup_axis(device, ABS_MT_TRACKING_ID, 0, 65535) < 0 ||
        setup_axis(device, ABS_MT_POSITION_X, 0, 4095) < 0 || setup_axis(device, ABS_MT_POSITION_Y, 0, 4095) < 0) {
        perror("Cannot configure test touchscreen"); close(device); return 1;
    }
    struct uinput_setup setup;
    memset(&setup, 0, sizeof(setup));
    snprintf(setup.name, sizeof(setup.name), "Android Tools Macro Test");
    setup.id.bustype = BUS_VIRTUAL;
    setup.id.vendor = 0x18d1;
    setup.id.product = 0x4ee7;
    setup.id.version = 1;
    if (ioctl(device, UI_DEV_SETUP, &setup) < 0 || ioctl(device, UI_DEV_CREATE) < 0) {
        perror("Cannot create test touchscreen"); close(device); return 1;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stdin, NULL, _IONBF, 0);
    puts("ANDROID_TOOLS_FIXTURE_READY");
    char line[128];
    int result = 0;
    while (fgets(line, sizeof(line), stdin)) {
        int count;
        char extra;
        if (sscanf(line, "B %d %c", &count, &extra) != 1 || count < 1 || count > 200000) { result = 1; break; }
        struct input_event *events = calloc((size_t)count, sizeof(*events));
        double *times = calloc((size_t)count, sizeof(*times));
        if (!events || !times) { free(events); free(times); result = 1; break; }
        double previous = 0;
        for (int index = 0; index < count; index++) {
            int type, code, value;
            double at;
            if (!fgets(line, sizeof(line), stdin) || sscanf(line, "%lf %d %d %d %c", &at, &type, &code, &value, &extra) != 4 ||
                at < previous || at > 86400000 || type < 0 || type > 3 || code < 0 || code > KEY_MAX) { result = 1; break; }
            previous = at; times[index] = at;
            events[index].type = (uint16_t)type; events[index].code = (uint16_t)code; events[index].value = value;
        }
        double origin = clock_ms();
        for (int index = 0; !result && index < count; index++) {
            while (clock_ms() < origin + times[index]) {
                struct pollfd input = { .fd = STDIN_FILENO, .events = POLLHUP | POLLERR };
                if (poll(&input, 1, 1) > 0 && input.revents & (POLLHUP | POLLERR)) { result = 1; break; }
            }
            if (!result && write(device, &events[index], sizeof(events[index])) != sizeof(events[index])) { perror("Cannot inject test input"); result = 1; }
        }
        free(events); free(times);
        if (result) break;
        puts("ANDROID_TOOLS_FIXTURE_DONE");
    }
    ioctl(device, UI_DEV_DESTROY);
    close(device);
    return result;
}
