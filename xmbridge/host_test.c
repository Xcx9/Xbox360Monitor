/* Compile the same plugin code with a strict mock of the small kernel API it uses. */
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "plugin.c"

static uint8_t input[REQUEST_BYTES] = {'X','M','Q','1'}, output[REPLY_BYTES];
static unsigned writes, reads, queried, handles;
static uint64_t input_length = REQUEST_BYTES, output_length = REPLY_BYTES;

NTSTATUS NtCreateFile(HANDLE *handle, uint32_t access, const OBJECT_ATTRIBUTES *attrs,
    IO_STATUS_BLOCK *io, const uint64_t *size, uint32_t attr, uint32_t share,
    uint32_t disposition, uint32_t options)
{
    (void)io;
    assert(!size && attr == FILE_ATTRIBUTE_NORMAL && share == (FILE_SHARE_READ | FILE_SHARE_WRITE));
    assert(disposition == FILE_OPEN && !attrs->root_directory);
    assert(options & FILE_SYNCHRONOUS_IO_NONALERT);
    const char *path = attrs->name->pointer;
    assert(strlen(path) == attrs->name->length);
    if (!strcmp(path, REQUEST)) {
        *handle = 1;
    } else if (!strcmp(path, REPLY)) {
        *handle = 2;
    } else {
        *handle = 0;
        for (unsigned i=0; i<4; i++)
            if (!strcmp(path, roots[i]))
                *handle = 3 + i;
        assert(*handle && (options & FILE_DIRECTORY_FILE));
        if (*handle == 6)
            return (NTSTATUS)0xC0000034;
    }
    assert(access == ((uint32_t)(*handle == 2 ? GENERIC_WRITE : GENERIC_READ) | SYNCHRONIZE));
    handles++;
    return 0;
}

NTSTATUS NtClose(HANDLE file)
{
    assert(file && handles);
    --handles;
    return 0;
}

NTSTATUS NtQueryInformationFile(HANDLE file, IO_STATUS_BLOCK *io, void *data, uint32_t size, uint32_t kind)
{
    (void)io;
    assert(file == 1 || file == 2);
    assert(size == sizeof(FILE_NETWORK_OPEN_INFORMATION) && kind == FILE_NETWORK_OPEN_INFORMATION_CLASS);
    ((FILE_NETWORK_OPEN_INFORMATION *)data)->end_of_file = file == 1 ? input_length : output_length;
    return 0;
}

NTSTATUS NtQueryVolumeInformationFile(HANDLE file, IO_STATUS_BLOCK *io, void *data, uint32_t size, uint32_t kind)
{
    (void)io;
    assert(file >= 3 && file < 6 && size == sizeof(FILE_FS_SIZE_INFORMATION));
    assert(kind == FILE_FS_SIZE_INFORMATION_CLASS);
    queried++;
    if (file == 5)
        return (NTSTATUS)0xC0000001;
    FILE_FS_SIZE_INFORMATION *v = data;
    v->bytes_per_sector = 512;
    v->sectors_per_allocation_unit = 8;
    v->total_allocation_units = file == 3 ? 0x100000005ULL : 0x1000000;
    v->available_allocation_units = file == 3 ? 0x100000003ULL : 0;
    return 0;
}

NTSTATUS NtReadFile(HANDLE file, HANDLE event, void *apc, void *ctx, IO_STATUS_BLOCK *io,
    void *buf, uint32_t size, const uint64_t *offset)
{
    assert(file == 1 && !event && !apc && !ctx && !*offset && size == sizeof input);
    memcpy(buf, input, size);
    io->information = size;
    reads++;
    return 0;
}

NTSTATUS NtWriteFile(HANDLE file, HANDLE event, void *apc, void *ctx, IO_STATUS_BLOCK *io,
    const void *buf, uint32_t size, const uint64_t *offset)
{
    assert(file == 2 && !event && !apc && !ctx && !*offset && size == sizeof output);
    memcpy(output, buf, size);
    io->information = size;
    writes++;
    return 0;
}

NTSTATUS KeDelayExecutionThread(uint32_t mode, uint32_t alert, const int64_t *interval)
{
    assert(mode == KERNEL_MODE && !alert && *interval == -20000000);
    return -1;
}

int main(void)
{
    State state = {0};
    poll_request(&state);
    input[0] = 'Z';
    for (unsigned i=0; i<16; i++)
        input[4+i] = (uint8_t)i;
    poll_request(&state);
    input[0] = 'X';
    input_length = 1;
    poll_request(&state);
    assert(!queried && !writes && reads == 2 && !handles);
    input_length = REQUEST_BYTES;
    poll_request(&state);
    poll_request(&state);
    assert(queried == 3 && writes == 1 && state.sequence == 1 && !handles);
    assert(fwrite(output, 1, sizeof output, stdout) == sizeof output);
    input[4]++;
    output_length++;
    poll_request(&state);
    assert(state.sequence == 2 && writes == 1 && !handles);
    plugin_main(0);
    return 0;
}
