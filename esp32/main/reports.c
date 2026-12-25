#include "reports.h"

#include <math.h>
#include <string.h>

// Both descriptors are identical to scripts/usb-gadget.sh. Two interfaces,
// no report IDs, even when macOS switches interface zero into boot protocol.
const uint8_t pk_keyboard_descriptor[63] = {
    0x05,0x01,0x09,0x06,0xa1,0x01,0x05,0x07,0x19,0xe0,0x29,0xe7,0x15,0x00,0x25,0x01,
    0x75,0x01,0x95,0x08,0x81,0x02,0x95,0x01,0x75,0x08,0x81,0x01,0x95,0x05,0x75,0x01,
    0x05,0x08,0x19,0x01,0x29,0x05,0x91,0x02,0x95,0x01,0x75,0x03,0x91,0x01,0x95,0x06,
    0x75,0x08,0x15,0x00,0x25,0x65,0x05,0x07,0x19,0x00,0x29,0x65,0x81,0x00,0xc0
};
const uint8_t pk_pointer_descriptor[58] = {
    0x05,0x01,0x09,0x02,0xa1,0x01,0x09,0x01,0xa1,0x00,0x05,0x09,0x19,0x01,0x29,0x08,
    0x15,0x00,0x25,0x01,0x95,0x08,0x75,0x01,0x81,0x02,0x05,0x01,0x09,0x30,0x09,0x31,
    0x16,0x00,0x00,0x26,0xff,0x7f,0x75,0x10,0x95,0x02,0x81,0x02,0x09,0x38,0x15,0x81,
    0x25,0x7f,0x75,0x08,0x95,0x01,0x81,0x06,0xc0,0xc0
};

static bool tap(const pk_hid_io *io, uint8_t modifier, uint8_t key)
{
    uint8_t frame[8] = {modifier, 0, key};
    bool ok = io->send(PK_KEYBOARD, frame, 8, 1000);
    if (ok) io->wait(25);
    memset(frame, 0, sizeof(frame));
    // Always release, including when a previous transfer timed out.
    if (!io->send(PK_KEYBOARD, frame, 8, 3000) || !ok) return false;
    io->wait(25);
    return true;
}

bool pk_wake(const pk_hid_io *io)
{
    if (!tap(io, 0x02, 0)) return false;
    io->wait(800);
    return true;
}

bool pk_lock(const pk_hid_io *io)
{
    return tap(io, 0x09, 0x14); // Control + GUI + Q
}

bool pk_type(const pk_hid_io *io, const uint8_t *text, size_t length, bool enter)
{
    static const char plain[] = "abcdefghijklmnopqrstuvwxyz1234567890-=[]\\;'\x60,./ ";
    static const char shift[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()_+{}|:\"~<>?";
    for (size_t i = 0; i < length; i++) {
        if (text[i] < 32 || text[i] > 126) return false;
    }
    for (size_t i = 0; i < length; i++) {
        const char *p = strchr(plain, text[i]);
        uint8_t mod = p ? 0 : 2;
        if (!p) p = strchr(shift, text[i]);
        if (!p) return false;
        unsigned pos = p - (mod ? shift : plain);
        // Letters and digits are contiguous. Skip enter through space, then non-US #.
        uint8_t code = pos < 36 ? 4 + pos : pos < 41 ? 0x2d + pos - 36 :
                       pos < 47 ? 0x33 + pos - 41 : 0x2c;
        if (!tap(io, mod, code)) return false;
    }
    return !enter || tap(io, 0, 0x28);
}

bool pk_allow_click(pk_bucket *bucket, int64_t now, bool twice)
{
    const int64_t refill = 250000, capacity = 8 * refill;
    if (now < bucket->updated) return false;
    int64_t elapsed = now - bucket->updated;
    bucket->updated = now;
    if (elapsed >= capacity - bucket->credit) bucket->credit = capacity;
    else bucket->credit += elapsed;
    int64_t cost = (twice ? 2 : 1) * refill;
    if (bucket->credit < cost) return false;
    bucket->credit -= cost;
    return true;
}

bool pk_state_fresh(int64_t updated, int64_t now)
{
    return updated > 0 && updated <= now && now - updated <= 45000000;
}

static uint16_t coord(double normalized)
{
    // Match Python round() even on targets whose lround() rounds ties away from zero.
    double value = normalized * 32767.0;
    uint16_t lower = (uint16_t)value;
    double fraction = value - lower;
    return lower + (fraction > 0.5 || (fraction == 0.5 && (lower & 1)));
}

bool pk_click(const pk_hid_io *io, double x, double y, uint8_t mask, bool twice)
{
    if (!isfinite(x) || !isfinite(y) || x < 0 || x > 1 || y < 0 || y > 1 ||
        (mask != 1 && mask != 2 && mask != 4)) return false;
    uint16_t a = coord(x), b = coord(y);
    uint8_t frame[6] = {0, a, a >> 8, b, b >> 8, 0};
    for (int i = 0; i < (twice ? 2 : 1); i++) {
        if (i) io->wait(80);
        bool ok = io->send(PK_POINTER, frame, 6, 1000);
        if (ok) {
            io->wait(30);
            frame[0] = mask;
            ok = io->send(PK_POINTER, frame, 6, 1000);
            if (ok) io->wait(40);
        }
        frame[0] = 0;
        if (!io->send(PK_POINTER, frame, 6, 3000) || !ok) return false;
    }
    return true;
}
