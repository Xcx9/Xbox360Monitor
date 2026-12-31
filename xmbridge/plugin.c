/* XMBridge v0.1. A fixed-size disk-space query, with no network server.
 * Only the two preinstalled protocol files and four constant device roots
 * are opened. No filename or kernel call is selected by the request bytes. */
#include <stddef.h>
#include <stdint.h>
#include "xsdk/plugin.h"

#define HDD "\\Device\\Harddisk0\\Partition1\\"
#define FOLDER HDD "XMBridge\\"
#define REQUEST FOLDER "request.bin"
#define REPLY FOLDER "status.bin"

enum { TOKEN = 16, REQUEST_BYTES = 20, RECORD = 24, REPLY_BYTES = 136 };
static const char *const roots[] = {
    HDD, "\\Device\\Mass0\\", "\\Device\\Mass1\\", "\\Device\\Mass2\\"
};

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)(v >> 16);
    p[2] = (uint8_t)(v >> 8);
    p[3] = (uint8_t)v;
}

static void put64(uint8_t *p, uint64_t v)
{
    put32(p, (uint32_t)(v >> 32));
    put32(p + 4, (uint32_t)v);
}

/* FILE_OPEN never creates a file, even if a component is missing. */
static NTSTATUS open_existing(const char *path, uint32_t access, uint32_t flags, HANDLE *file)
{
    uint16_t n = 0;
    while (path[n])
        ++n;
    const ANSI_STRING name = {n, (uint16_t)(n + 1), path};
    const OBJECT_ATTRIBUTES attrs = {0, &name, 0};
    IO_STATUS_BLOCK io;
    return NtCreateFile(file, access | SYNCHRONIZE, &attrs, &io, NULL,
                        FILE_ATTRIBUTE_NORMAL, FILE_SHARE_READ | FILE_SHARE_WRITE,
                        FILE_OPEN, FILE_SYNCHRONOUS_IO_NONALERT | flags);
}

static bool exchange(bool sending, uint8_t *data, uint32_t size)
{
    HANDLE file;
    if (!NT_SUCCESS(open_existing(sending ? REPLY : REQUEST, sending ? GENERIC_WRITE : GENERIC_READ,
                                  FILE_NON_DIRECTORY_FILE, &file)))
        return false;
    FILE_NETWORK_OPEN_INFORMATION info;
    IO_STATUS_BLOCK io;
    NTSTATUS status = NtQueryInformationFile(file, &io, &info, sizeof info, FILE_NETWORK_OPEN_INFORMATION_CLASS);
    bool ok = false;
    if (NT_SUCCESS(status) && info.end_of_file == size) {
        const uint64_t zero = 0;
        status = sending ? NtWriteFile(file, 0, NULL, NULL, &io, data, size, &zero)
                         : NtReadFile(file, 0, NULL, NULL, &io, data, size, &zero);
        ok = NT_SUCCESS(status) && io.information == size;
    }
    return NT_SUCCESS(NtClose(file)) && ok;
}

static void volume(const char *path, uint8_t *out)
{
    HANDLE file;
    NTSTATUS status = open_existing(path, GENERIC_READ, FILE_DIRECTORY_FILE, &file);
    if (NT_SUCCESS(status)) {
        IO_STATUS_BLOCK io;
        FILE_FS_SIZE_INFORMATION size = {0};
        status = NtQueryVolumeInformationFile(file, &io, &size, sizeof size, FILE_FS_SIZE_INFORMATION_CLASS);
        (void)NtClose(file);
        if (NT_SUCCESS(status)) {
            const uint64_t block = (uint64_t)size.bytes_per_sector * size.sectors_per_allocation_unit;
            put32(out + 4, block > UINT32_MAX ? 0 : (uint32_t)block);
            put64(out + 8, size.total_allocation_units);
            put64(out + 16, size.available_allocation_units);
        }
    }
    put32(out, (uint32_t)status);
}

typedef struct {
    uint8_t last[TOKEN];
    uint32_t sequence;
} State;

static void poll_request(State *state)
{
    uint8_t request[REQUEST_BYTES];
    if (!exchange(false, request, sizeof request) ||
        request[0] != 'X' || request[1] != 'M' || request[2] != 'Q' || request[3] != '1')
        return;
    uint8_t different = 0, nonzero = 0;
    for (unsigned i = 0; i < TOKEN; ++i) {
        nonzero |= request[4 + i];
        different |= request[4 + i] ^ state->last[i];
    }
    if (!nonzero || !different)
        return;

    /* At most one attempt per token, including when a disk or the reply file is unavailable. */
    uint8_t response[REPLY_BYTES];
    response[0] = 'X';
    response[1] = 'M';
    response[2] = 'R';
    response[3] = '1';
    for (unsigned i = 24; i < REPLY_BYTES - TOKEN; ++i)
        response[i] = 0;
    for (unsigned i = 0; i < TOKEN; ++i) {
        state->last[i] = request[4 + i];
        response[4 + i] = request[4 + i];
        response[REPLY_BYTES - TOKEN + i] = request[4 + i];
    }
    put32(response + 20, ++state->sequence);
    for (unsigned i = 0; i < sizeof roots / sizeof roots[0]; ++i)
        volume(roots[i], response + 24 + RECORD * i);
    (void)exchange(true, response, sizeof response);
}

void plugin_main(HANDLE module)
{
    (void)module;
    State state = {0};
    const int64_t delay = -20000000; /* Two seconds, relative, in 100 ns units. */
    while (NT_SUCCESS(KeDelayExecutionThread(KERNEL_MODE, 0, &delay)))
        poll_request(&state);
}
