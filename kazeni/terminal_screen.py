"""Bounded VT screen for Studio's guest PTY. Parsing produces only text and cell styles."""
import codecs
from collections import deque
from dataclasses import dataclass
import unicodedata

SCROLLBACK = 200
_GRAPHICS = str.maketrans("`abcdefghijklmnopqrstuvwxyz{|}~", "◆▒␉␌␍␊°±␤␋┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·")


@dataclass(frozen=True)
class Style:
    fg: int | tuple | None = None
    bg: int | tuple | None = None
    bold: bool = False
    underline: bool = False
    reverse: bool = False


DEFAULT = Style()
BLANK = (" ", DEFAULT)
_ESC_STRINGS = "]PX^_"
_C1_STRINGS = "\x90\x98\x9d\x9e\x9f"


class TerminalScreen:
    def __init__(self, rows, cols):
        self.rows, self.cols = rows, cols
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.state, self.sequence = "ground", ""
        self.history = deque(maxlen=SCROLLBACK)
        self.primary = None
        self._reset()

    def _line(self):
        return [(" ", self.style)] * self.cols

    def _reset(self):
        self.style = DEFAULT
        self.lines = [self._line() for _ in range(self.rows)]
        self.top, self.bottom = 0, self.rows - 1
        self.x = self.y = 0
        self.origin = self.bracketed = self.application = False
        self.cursor_visible = self.wrap = True
        self.charsets, self.shift = ["B", "B"], 0
        self.saved = (0, 0, DEFAULT)
        self.primary = None
        self.history.clear()

    def resize(self, rows, cols):
        if (rows, cols) == (self.rows, self.cols):
            return
        self.lines, self.y = self._resize_grid(self.lines, self.y, rows, cols, self.primary is None)
        if self.primary is not None:
            lines, x, y, style, _, _ = self.primary
            lines, y = self._resize_grid(lines, y, rows, cols, True)
            self.primary = lines, min(x, cols - 1), y, style, 0, rows - 1
        self.rows, self.cols = rows, cols
        self.x = min(self.x, cols - 1)
        self.top, self.bottom = 0, rows - 1

    def _resize_grid(self, lines, y, rows, cols, keep_history):
        if y >= rows:
            trim = y - rows + 1
            if keep_history:
                self.history.extend(lines[:trim])
            lines, y = lines[trim:], y - trim
        grid = []
        for line in lines[:rows]:
            resized = (line + [BLANK] * max(0, cols - len(line)))[:cols]
            if len(line) > cols and line[cols] is None:
                resized[-1] = BLANK
            grid.append(resized)
        grid.extend([[BLANK] * cols for _ in range(rows - len(grid))])
        return grid, min(y, rows - 1)

    def feed(self, output):
        for char in self.decoder.decode(output):
            self._read(char)

    def _read(self, char):
        if self.state.startswith("string"):
            if char in ("\x07", "\x18", "\x1a", "\x9c") or (char == "\\" and self.state == "string_escape"):
                self.state = "ground"
            else:
                self.state = "string_escape" if char == "\x1b" else "string"
            return
        if char in ("\x18", "\x1a"):
            self.state = "ground"
            return
        if char == "\x1b":
            self.state = "escape"
            return
        if char in _C1_STRINGS:
            self.state = "string"
            return
        if char == "\x9b":
            self.state, self.sequence = "csi", ""
            return
        if ord(char) < 32:
            self._control(char)
            return
        if self.state == "ground":
            if unicodedata.category(char) not in ("Cc", "Cf", "Cs", "Zl", "Zp"):
                self._put(char)
        elif self.state == "csi":
            if "@" <= char <= "~":
                self._csi(char, self.sequence)
                self.state = "ground"
            elif " " <= char <= "?" and len(self.sequence) < 64:
                self.sequence += char
            else:
                self.state = "discard_csi"
        elif self.state == "discard_csi":
            if "@" <= char <= "~":
                self.state = "ground"
        elif self.state == "escape":
            self._escape(char)
        elif self.state == "charset":
            self.charsets[int(self.sequence == ")")] = char
            self.state = "ground"
        elif self.state == "intermediate" and "0" <= char <= "~":
            self.state = "ground"

    def _control(self, char):
        if char == "\r":
            self.x = 0
        elif char in ("\n", "\x0b", "\x0c"):
            self.x = min(self.x, self.cols - 1)
            self._index()
        elif char == "\b":
            self.x = max(0, min(self.x, self.cols - 1) - 1)
        elif char == "\t":
            self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
        elif char in ("\x0e", "\x0f"):
            self.shift = int(char == "\x0e")

    def _escape(self, char):
        self.state = "ground"
        if char in _ESC_STRINGS:
            self.state = "string"
        elif char == "[":
            self.state, self.sequence = "csi", ""
        elif char in ("(", ")"):
            self.state, self.sequence = "charset", char
        elif " " <= char <= "/":
            self.state = "intermediate"
        elif char == "7":
            self._save()
        elif char == "8":
            self._restore()
        elif char in ("D", "E"):
            if char == "E":
                self.x = 0
            self._index()
        elif char == "M":
            if self.y == self.top:
                self._scroll(1, down=True)
            else:
                self.y = max(0, self.y - 1)
        elif char == "c":
            self._reset()

    def _put(self, char):
        if self.charsets[self.shift] == "0":
            char = char.translate(_GRAPHICS)
        if unicodedata.category(char) in ("Mn", "Me"):
            line = self.lines[self.y]
            index = self.x - 1
            if index >= 0 and line[index] is None:
                index -= 1
            if index >= 0 and len(line[index][0]) < 8:
                previous, style = line[index]
                line[index] = (previous + char, style)
            return
        width = 2 if self.cols > 1 and unicodedata.east_asian_width(char) in ("W", "F") else 1
        if self.x + width > self.cols:
            if self.wrap:
                self.x = 0
                self._index()
            else:
                self.x = self.cols - width
        self._erase(self.y, self.x, self.x + width)
        line = self.lines[self.y]
        line[self.x] = (char, self.style)
        if width == 2:
            line[self.x + 1] = None
        self.x += width

    def _index(self):
        if self.y == self.bottom:
            self._scroll(1)
        else:
            self.y = min(self.rows - 1, self.y + 1)

    def _scroll(self, count, down=False, top=None):
        top = self.top if top is None else top
        count = min(count, self.bottom - top + 1)
        blank = [self._line() for _ in range(count)]
        if down:
            self.lines[top:self.bottom + 1] = blank + self.lines[top:self.bottom + 1 - count]
        else:
            if self.primary is None and top == 0 and self.bottom == self.rows - 1:
                self.history.extend(self.lines[:count])
            self.lines[top:self.bottom + 1] = self.lines[top + count:self.bottom + 1] + blank

    def _save(self):
        self.saved = self.x, self.y, self.style

    def _restore(self):
        x, y, self.style = self.saved
        self.x, self.y = min(x, self.cols - 1), min(y, self.rows - 1)

    def _erase(self, row, start, end):
        line = self.lines[row]
        if start >= end:
            return
        if line[start] is None:
            start -= 1
        if end < self.cols and line[end] is None:
            end += 1
        line[start:end] = [(" ", self.style)] * (end - start)

    def _move(self, x, y):
        top, bottom = (self.top, self.bottom) if self.origin else (0, self.rows - 1)
        self.x = max(0, min(x, self.cols - 1))
        self.y = max(top, min(y, bottom))

    def _csi(self, command, argument):
        private = argument.startswith("?")
        argument = argument.removeprefix("?")
        if any(char not in "0123456789;" for char in argument):
            return
        parameters = [int(value or "0") for value in argument.split(";")]
        count = parameters[0] or 1
        second = (parameters[1] or 1) if len(parameters) > 1 else 1
        x, y = min(self.x, self.cols - 1), self.y
        home = self.top if self.origin else 0
        if private:
            if command in ("h", "l"):
                for mode in parameters:
                    self._mode(mode, command == "h")
        elif command in ("H", "f"):
            self._move(second - 1, home + count - 1)
        elif command in ("G", "`"):
            self._move(count - 1, y)
        elif command == "d":
            self._move(x, home + count - 1)
        elif command == "A":
            self._move(x, y - count)
        elif command in ("B", "e"):
            self._move(x, y + count)
        elif command in ("C", "a"):
            self._move(x + count, y)
        elif command == "D":
            self._move(x - count, y)
        elif command == "E":
            self._move(0, y + count)
        elif command == "F":
            self._move(0, y - count)
        elif command in ("J", "K"):
            self._clear(command, parameters[0], x, y)
        elif command == "X":
            self._erase(y, x, min(x + count, self.cols))
        elif command in ("@", "P"):
            self._shift_cells(command, x, y, count)
        elif command in ("L", "M") and self.top <= y <= self.bottom:
            self._scroll(count, down=command == "L", top=y)
        elif command in ("S", "T"):
            self._scroll(count, down=command == "T")
        elif command == "m":
            self._style(parameters)
        elif command == "s":
            self._save()
        elif command == "u":
            self._restore()
        elif command == "r":
            bottom = parameters[1] if len(parameters) > 1 else 0
            bottom = min(bottom or self.rows, self.rows)
            if count < bottom:
                self.top, self.bottom = count - 1, bottom - 1
                self._move(0, self.top if self.origin else 0)

    def _clear(self, command, mode, x, y):
        if command == "J" and mode == 3:
            self.history.clear()
        if mode not in (0, 1, 2):
            return
        first, last = (y, y) if command == "K" else (0, self.rows - 1)
        if mode != 1:
            self._erase(y, x if mode == 0 else 0, self.cols)
            for row in range(y + 1, last + 1):
                self._erase(row, 0, self.cols)
        if mode != 0:
            self._erase(y, 0, x + 1 if mode == 1 else self.cols)
            for row in range(first, y):
                self._erase(row, 0, self.cols)

    def _shift_cells(self, command, x, y, count):
        count = min(count, self.cols - x)
        line = self.lines[y]
        if line[x] is None:
            self._erase(y, x, x + 1)
        boundary = self.cols - count if command == "@" else x + count
        if boundary < self.cols and line[boundary] is None:
            self._erase(y, boundary, boundary + 1)
        blank = [(" ", self.style)] * count
        if command == "@":
            line[x:] = blank + line[x:boundary]
        else:
            line[x:] = line[boundary:] + blank

    def _mode(self, mode, enabled):
        if mode == 1:
            self.application = enabled
        elif mode == 6:
            self.origin = enabled
            self._move(0, self.top if enabled else 0)
        elif mode == 7:
            self.wrap = enabled
        elif mode == 25:
            self.cursor_visible = enabled
        elif mode == 2004:
            self.bracketed = enabled
        elif mode in (47, 1047, 1049):
            if enabled and self.primary is None:
                self.primary = self.lines, self.x, self.y, self.style, self.top, self.bottom
                self.lines = [self._line() for _ in range(self.rows)]
                self.top, self.bottom = 0, self.rows - 1
                self.x = self.y = 0
            elif not enabled and self.primary is not None:
                self.lines, self.x, self.y, self.style, self.top, self.bottom = self.primary
                self.primary = None

    def _style(self, parameters):
        fg, bg, bold, underline, reverse = (
            self.style.fg, self.style.bg, self.style.bold, self.style.underline, self.style.reverse)
        values = iter(parameters)
        for value in values:
            if value == 0:
                fg = bg = None
                bold = underline = reverse = False
            elif value in (1, 22):
                bold = value == 1
            elif value in (4, 24):
                underline = value == 4
            elif value in (7, 27):
                reverse = value == 7
            elif 30 <= value <= 37 or 90 <= value <= 97 or value == 39:
                fg = (value - 30 if value < 38 else value - 82) if value != 39 else None
            elif 40 <= value <= 47 or 100 <= value <= 107 or value == 49:
                bg = (value - 40 if value < 48 else value - 92) if value != 49 else None
            elif value in (38, 48):
                mode = next(values, None)
                if mode == 5:
                    shade = next(values, 0)
                    color = shade if 0 <= shade <= 255 else None
                elif mode == 2:
                    color = tuple(min(255, next(values, 0)) for _ in range(3))
                else:
                    continue
                if value == 38:
                    fg = color
                else:
                    bg = color
        self.style = Style(fg, bg, bold, underline, reverse)
