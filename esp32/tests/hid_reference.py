"""Expected USB reports and millisecond delays for the host and QEMU tests."""

import struct

# Fixed HID report descriptors, independent of the firmware build.
DESCRIPTORS = {
    "keyboard": bytes.fromhex(
        "05010906a101050719e029e71500250175019508810295017508810195057501"
        "050819012905910295017503910195067508150025650507190029658100c0"
    ),
    "pointer": bytes.fromhex(
        "05010902a1010901a10005091901290815002501950875018102050109300931"
        "16000026ff7f75109502810209381581257f750895018106c0c0"
    ),
}

# US ANSI legends indexed by USB usage. Leave 0x32 (non-US #) unmapped.
KEYS = {
    char: (modifier, usage)
    for start, plain, shifted in (
        (0x04, "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
        (0x1E, "1234567890", "!@#$%^&*()"),
        (0x2D, "-=[]\\", "_+{}|"),
        (0x33, ";'`,./", ':"~<>?'),
    )
    for modifier, legends in ((0, plain), (2, shifted))
    for usage, char in enumerate(legends, start)
}
KEYS[" "] = (0, 0x2C)


def expected_hid(action, *args):
    if action == "click":
        x, y, button, twice = args
        mask = {"left": 1, "right": 2, "middle": 4}[button]
        frames = [
            struct.pack("<BHHb", b, round(x * 32767), round(y * 32767), 0)
            for b in (0, mask, 0)
        ]
        return (frames * 2, [30, 40, 80, 30, 40]) if twice else (frames, [30, 40])
    if action == "wake":
        return [bytes.fromhex("0200000000000000"), bytes(8)], [25, 25, 800]
    if action == "lock":
        return [bytes.fromhex("0900140000000000"), bytes(8)], [25, 25]
    if action != "type_text":
        raise ValueError(action)
    text, enter = args if len(args) == 2 else (args[0], True)
    keys = [KEYS[char] for char in text]
    if enter:
        keys.append((0, 0x28))
    frames = []
    for modifier, usage in keys:
        frames.extend((struct.pack("BxB5x", modifier, usage), bytes(8)))
    return frames, [25] * len(frames)
