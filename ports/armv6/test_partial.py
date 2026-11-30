import unittest

import display


class PanelRAM:
    """SSD1680 RAM address progression in X-increasing, Y-increasing mode."""

    width, height = 122, 250
    stride = 16
    full_window = (0, 0, 15, 249)

    def __init__(self):
        self.planes = {reg: bytearray([0xA5] * 4000) for reg in (0x24, 0x26)}
        self.window = self.full_window
        self.cursor = (0, 0)
        self.command = None
        self.before_patch = None
        self.patched = set()
        self.activations = []

    def SetWindow(self, x0, y0, x1, y1):
        if not (0 <= x0 <= x1 < 128 and 0 <= y0 <= y1 < self.height):
            raise AssertionError(f"Invalid pixel window {(x0, y0, x1, y1)}")
        self.window = x0 // 8, y0, x1 // 8, y1

    def SetCursor(self, x_byte, y):
        self.cursor = x_byte, y

    def send_command(self, register):
        if register == 0x20:
            raise AssertionError("Unexpected extra display activation")
        self.command = register

    def send_data(self, value):
        if self.command in self.planes:
            self.send_data2([value])
        elif self.command not in (0x3C, 0x01, 0x11):
            raise AssertionError(f"Unexpected register {self.command:#04x}")

    def send_data2(self, data):
        plane = self.planes[self.command]
        patch = self.window != self.full_window and self.command == 0x24
        if patch and self.before_patch is None:
            self.before_patch = bytes(plane)
        left, top, right, bottom = self.window
        x, y = self.cursor
        if not (left <= x <= right and top <= y <= bottom):
            raise AssertionError(f"Byte cursor {(x, y)} outside {self.window}")
        for byte in data:
            offset = y * self.stride + x
            plane[offset] = byte
            if patch:
                self.patched.add(offset)
            x += 1
            if x > right:
                x = left
                y = y + 1 if y < bottom else top
        self.cursor = x, y

    def TurnOnDisplayPart(self):
        self.activations.append(tuple(bytes(self.planes[reg]) for reg in (0x26, 0x24)))


class PartialWindowTest(unittest.TestCase):
    def test_differential_refresh_reconstructs_both_planes(self):
        # Asymmetric rows and neighbours expose transposed, shifted, and mispacked writes.
        previous = bytes((index * 73 + 61) & (0xC0 if index % 16 == 15 else 0xFF)
                         for index in range(4000))
        cases = {
            "top left": [(0, 0)],
            "byte and row boundaries": [(47, 8), (48, 8), (47, 9), (48, 9)],
            "two separate regions": [(25, 27), (26, 27), (78, 199)],
            "visible right and bottom edges": [(120, 249), (121, 249), (121, 248)],
        }
        for name, pixels in cases.items():
            new = bytearray(previous)
            offsets = set()
            for x, y in pixels:
                offset = y * 16 + x // 8
                new[offset] ^= 0x80 >> (x % 8)
                offsets.add(offset)
            for old, current in ((previous, bytes(new)), (bytes(new), previous)):
                with self.subTest(case=name, reverse=old != previous):
                    panel = PanelRAM()
                    display.partial_v4(panel, old, current)
                    self.assertEqual(panel.before_patch, old)
                    self.assertEqual(panel.activations, [(old, current)])
                    self.assertEqual(panel.patched, offsets)


if __name__ == "__main__":
    unittest.main()
