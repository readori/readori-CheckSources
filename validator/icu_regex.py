"""Regular expressions as the App reads them (ICU, `NSRegularExpression`), run by Python.

A rule's regex may be written in ways only ICU knows (`\\p{P}`, `\\h`, `\\R`, `\\Q..\\E`, `\\z`, `(?<n>..)`, `\\k<n>`, `\\x{..}`, a `(?i)` in the
middle, a look-behind of several lengths), and what both know is not always the same thing: where a line ends, what `.` takes, which braces
are an error. `compile` turns a pattern into the same thing for `re`, or for the `regex` module when `re` has no such thing. It raises

* `re.error` for a pattern the App cannot use either, and
* `NotJudged` (a `re.error` too) when the App may well be able to use it but this computer cannot tell. Nobody may call a source broken for that.

What the App really does is recorded in tests/fixtures/icu_regex_truth.json; the grammar below follows it.
"""

from __future__ import annotations

import functools
import re
import sys
import time
import unicodedata
from typing import Any, Iterator

try:  # optional, listed in requirements-validate-sources.txt
    import regex as _regex  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - depends on the environment
    _regex = None

try:  # Python 3.11+: `re._parser`; older versions had `sre_parse`
    import re._parser as _sre  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    import sre_parse as _sre  # type: ignore[import-not-found,no-redef]


UNJUDGED = "电脑无法判断这条正则，结果以 App 为准"


class NotJudged(re.error):
    """The App may be able to use this pattern; this computer has no equivalent of it."""


_HORIZONTAL = ((0x09, 0x09), (0x20, 0x20), (0xA0, 0xA0), (0x1680, 0x1680), (0x2000, 0x200A), (0x202F, 0x202F), (0x205F, 0x205F), (0x3000, 0x3000))
_VERTICAL = ((0x0A, 0x0D), (0x85, 0x85), (0x2028, 0x2029))
# A line ends at any of `_VERTICAL`; `\r\n` is one end, not two.
_ENDS = "\\n\\x0b\\x0c\\r\\x85\\u2028\\u2029"
_ENDS_BUT_LF = "\\x0b\\x0c\\r\\x85\\u2028\\u2029"
_LF = "\\n(?<!\\r\\n)"  # a `\n` that is not the second half of `\r\n`
_AT_THE_END = "(?=\\Z|\\r\\n\\Z|%s\\Z|[%s]\\Z)" % (_LF, _ENDS_BUT_LF)  # `$`, `\Z`
_AT_LINE_END = "(?=[%s]|%s|\\Z)" % (_ENDS_BUT_LF, _LF)  # `$` with `(?m)`
_AT_LINE_START = "(?<![^%s])(?:(?!\\Z|\\n(?<=\\r\\n))|\\A)" % _ENDS  # `^` with `(?m)`
_NOT_INSIDE_CRLF = "(?!\\n(?<=\\r\\n))"
_SPACE_IN_COMMENTS = "\t\n\x0b\x0c\r \x85\u200e\u200f\u2028\u2029"
_META = "\\.[](){}*+?^$|"
_GROUP_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_FLAGS = re.compile(r"\(\?([a-zA-Z]*)(?:-([a-zA-Z]*))?([:)])")
_INTERVAL = re.compile(r"\{(\d+)(?:(,)(\d*))?\}")
_HEX = re.compile(r"\\(?:x(?:\{([0-9A-Fa-f]{1,8})\}|([0-9A-Fa-f]{1,2}))|u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8}))")
_SAME_ESCAPES = "Anrtfa"  # the same letter means the same thing in `re`
_OTHER_ESCAPES = "GX"  # ... in the `regex` module
_CASED_PROPERTY = re.compile("(?:is|gc=|generalcategory=)?(?:l[ult]|lower|upper|(?:lower|upper|title)case(?:letter)?)|java.*case")
# `[:name:]`; what the other names hold differs between the engines
_POSIX = {"alpha": "\\p{Alphabetic}", "lower": "\\p{Lowercase}", "upper": "\\p{Uppercase}", "punct": "\\p{P}",
          "digit": "\\d", "alnum": "\\p{Alphabetic}\\d", "space": "s"}


def _table(text: str) -> tuple[tuple[int, int], ...]:
    return tuple((int(low, 16), int(high or low, 16)) for low, _dash, high in (part.partition("-") for part in text.split()))


# `\w` in ICU: \p{Alphabetic}, \p{M}, \p{Nd}, \p{Pc}, U+200C, U+200D.  Python's has no combining marks, but has `²` and `①`.  Written out because
# `re` has no properties; Unicode 15.0, unassigned characters between two ranges are left in.
_WORD_RANGES = _table("""
30-39 41-5a 5f 61-7a aa b5 ba c0-d6 d8-f6 f8-2c1 2c6-2d1 2e0-2e4 2ec 2ee 300-374 376-37d 37f 386 388-3f5 3f7-481 483-559 560-588 591-5bd 5bf
5c1-5c2 5c4-5c5 5c7-5f2 610-61a 620-669 66e-6d3 6d5-6dc 6df-6e8 6ea-6fc 6ff 710-7f5 7fa-7fd 800-82d 840-85b 860-887 889-88e 898-8e1 8e3-963
966-96f 971-9f1 9fc 9fe-a75 a81-aef af9-b6f b71 b82-bef c00-c6f c80-c83 c85-d4e d54-d57 d5f-d6f d7a-df3 e01-e3a e40-e4e e50-e59 e81-f00 f18-f19
f20-f29 f35 f37 f39 f3e-f84 f86-fbc fc6 1000-1049 1050-109d 10a0-10fa 10fc-135f 1380-138f 13a0-13fd 1401-166c 166f-167f 1681-169a 16a0-16ea
16ee-1734 1740-17d3 17d7 17dc-17e9 180b-180d 180f-193b 1946-19d9 1a00-1a1b 1a20-1a99 1aa7 1ab0-1b59 1b6b-1b73 1b80-1bf3 1c00-1c37 1c40-1c7d
1c80-1cbf 1cd0-1cd2 1cd4-1fbc 1fbe 1fc2-1fcc 1fd0-1fdb 1fe0-1fec 1ff2-1ffc 200c-200d 203f-2040 2054 2071 207f 2090-209c 20d0-20f0 2102 2107
210a-2113 2115 2119-211d 2124 2126 2128 212a-212d 212f-2139 213c-213f 2145-2149 214e 2160-2188 24b6-24e9 2c00-2ce4 2ceb-2cf3 2d00-2d6f 2d7f-2dff
2e2f 3005-3007 3021-302f 3031-3035 3038-303c 3041-309a 309d-309f 30a1-30fa 30fc-318e 31a0-31bf 31f0-31ff 3400-4dbf 4e00-a48c a4d0-a4fd a500-a60c
a610-a672 a674-a67d a67f-a6f1 a717-a71f a722-a788 a78b-a827 a82c a840-a873 a880-a8c5 a8d0-a8f7 a8fb a8fd-a92d a930-a953 a960-a9c0 a9cf-a9d9
a9e0-aa59 aa60-aa76 aa7a-aadd aae0-aaef aaf2-ab5a ab5c-ab69 ab70-abea abec-d7fb f900-fb28 fb2a-fbb1 fbd3-fd3d fd50-fdc7 fdf0-fdfb fe00-fe0f
fe20-fe2f fe33-fe34 fe4d-fe4f fe70-fefc ff10-ff19 ff21-ff3a ff3f ff41-ff5a ff66-ffdc 10000-100fa 10140-10174 101fd-102e0 10300-1031f 1032d-1039d
103a0-103cf 103d1-10563 10570-10855 10860-10876 10880-1089e 108e0-108f5 10900-10915 10920-10939 10980-109b7 109be-109bf 10a00-10a3f 10a60-10a7c
10a80-10a9c 10ac0-10ac7 10ac9-10ae6 10b00-10b35 10b40-10b55 10b60-10b72 10b80-10b91 10c00-10cf2 10d00-10d39 10e80-10eac 10eb0-10f1c 10f27-10f50
10f70-10f85 10fb0-10fc4 10fe0-11046 11066-110ba 110c2 110d0-1113f 11144-11173 11176-111c4 111c9-111cc 111ce-111da 111dc 11200-11237 1123e-112a8
112b0-1144a 11450-11459 1145e-114c5 114c7-115c0 115d8-11640 11644-11659 11680-116b8 116c0-11739 11740-1183a 118a0-118e9 118ff-11943 11950-119e1
119e3-11a3e 11a47-11a99 11a9d 11ab0-11af8 11c00-11c40 11c50-11c59 11c72-11ef6 11f00-11f42 11f50-11fb0 12000-1246e 12480-12ff0 13000-1342f
13440-16a69 16a70-16af4 16b00-16b36 16b40-16b43 16b50-16b59 16b63-16e7f 16f00-16fe1 16fe3-1bc99 1bc9d-1bc9e 1cf00-1cf46 1d165-1d169 1d16d-1d172
1d17b-1d182 1d185-1d18b 1d1aa-1d1ad 1d242-1d244 1d400-1d6c0 1d6c2-1d6da 1d6dc-1d6fa 1d6fc-1d714 1d716-1d734 1d736-1d74e 1d750-1d76e 1d770-1d788
1d78a-1d7a8 1d7aa-1d7c2 1d7c4-1d7ff 1da00-1da36 1da3b-1da6c 1da75 1da84 1da9b-1e14e 1e290-1e2f9 1e4d0-1e8c4 1e8d0-1e959 1ee00-1eebb 1f130-1f149
1f150-1f169 1f170-1f189 1fbf0-323af e0100-e01ef""")
# \p{Grapheme_Extend} and \p{Cf}: `\b` never stands before one, and looks through them at the character in front
_EXTEND_RANGES = _table("""
ad 300-36f 483-489 591-5bd 5bf 5c1-5c2 5c4-5c5 5c7 600-605 610-61a 61c 64b-65f 670 6d6-6dd 6df-6e4 6e7-6e8 6ea-6ed 70f 711 730-74a 7a6-7b0 7eb-7f3
7fd 816-819 81b-823 825-827 829-82d 859-85b 890-89f 8ca-902 93a 93c 941-948 94d 951-957 962-963 981 9bc 9be 9c1-9c4 9cd 9d7 9e2-9e3 9fe-a02 a3c
a41-a51 a70-a71 a75 a81-a82 abc ac1-ac8 acd ae2-ae3 afa-b01 b3c b3e-b3f b41-b44 b4d-b57 b62-b63 b82 bbe bc0 bcd bd7 c00 c04 c3c c3e-c40 c46-c56
c62-c63 c81 cbc cbf cc2 cc6 ccc-cd6 ce2-ce3 d00-d01 d3b-d3c d3e d41-d44 d4d d57 d62-d63 d81 dca-dcf dd2-dd6 ddf e31 e34-e3a e47-e4e eb1 eb4-ebc
ec8-ece f18-f19 f35 f37 f39 f71-f7e f80-f84 f86-f87 f8d-fbc fc6 102d-1030 1032-1037 1039-103a 103d-103e 1058-1059 105e-1060 1071-1074 1082
1085-1086 108d 109d 135d-135f 1712-1714 1732-1733 1752-1753 1772-1773 17b4-17b5 17b7-17bd 17c6 17c9-17d3 17dd 180b-180f 1885-1886 18a9 1920-1922
1927-1928 1932 1939-193b 1a17-1a18 1a1b 1a56 1a58-1a60 1a62 1a65-1a6c 1a73-1a7f 1ab0-1b03 1b34-1b3a 1b3c 1b42 1b6b-1b73 1b80-1b81 1ba2-1ba5
1ba8-1ba9 1bab-1bad 1be6 1be8-1be9 1bed 1bef-1bf1 1c2c-1c33 1c36-1c37 1cd0-1cd2 1cd4-1ce0 1ce2-1ce8 1ced 1cf4 1cf8-1cf9 1dc0-1dff 200b-200f
202a-202e 2060-206f 20d0-20f0 2cef-2cf1 2d7f 2de0-2dff 302a-302f 3099-309a a66f-a672 a674-a67d a69e-a69f a6f0-a6f1 a802 a806 a80b a825-a826 a82c
a8c4-a8c5 a8e0-a8f1 a8ff a926-a92d a947-a951 a980-a982 a9b3 a9b6-a9b9 a9bc-a9bd a9e5 aa29-aa2e aa31-aa32 aa35-aa36 aa43 aa4c aa7c aab0 aab2-aab4
aab7-aab8 aabe-aabf aac1 aaec-aaed aaf6 abe5 abe8 abed fb1e fe00-fe0f fe20-fe2f feff ff9e-ff9f fff9-fffb 101fd 102e0 10376-1037a 10a01-10a0f
10a38-10a3f 10ae5-10ae6 10d24-10d27 10eab-10eac 10efd-10eff 10f46-10f50 10f82-10f85 11001 11038-11046 11070 11073-11074 1107f-11081 110b3-110b6
110b9-110ba 110bd 110c2-110cd 11100-11102 11127-1112b 1112d-11134 11173 11180-11181 111b6-111be 111c9-111cc 111cf 1122f-11231 11234 11236-11237
1123e 11241 112df 112e3-112ea 11300-11301 1133b-1133c 1133e 11340 11357 11366-11374 11438-1143f 11442-11444 11446 1145e 114b0 114b3-114b8 114ba
114bd 114bf-114c0 114c2-114c3 115af 115b2-115b5 115bc-115bd 115bf-115c0 115dc-115dd 11633-1163a 1163d 1163f-11640 116ab 116ad 116b0-116b5 116b7
1171d-1171f 11722-11725 11727-1172b 1182f-11837 11839-1183a 11930 1193b-1193c 1193e 11943 119d4-119db 119e0 11a01-11a0a 11a33-11a38 11a3b-11a3e
11a47 11a51-11a56 11a59-11a5b 11a8a-11a96 11a98-11a99 11c30-11c3d 11c3f 11c92-11ca7 11caa-11cb0 11cb2-11cb3 11cb5-11cb6 11d31-11d45 11d47
11d90-11d91 11d95 11d97 11ef3-11ef4 11f00-11f01 11f36-11f3a 11f40 11f42 13430-13440 13447-13455 16af0-16af4 16b30-16b36 16f4f 16f8f-16f92 16fe4
1bc9d-1bc9e 1bca0-1cf46 1d165 1d167-1d169 1d16e-1d182 1d185-1d18b 1d1aa-1d1ad 1d242-1d244 1da00-1da36 1da3b-1da6c 1da75 1da84 1da9b-1daaf
1e000-1e02a 1e08f 1e130-1e136 1e2ae 1e2ec-1e2ef 1e4ec-1e4ef 1e8d0-1e8d6 1e944-1e94a e0001-e01ef""")


def _char(code: int) -> str:
    return "\\x%02x" % code if code < 0x100 else "\\u%04x" % code if code < 0x10000 else "\\U%08x" % code


def _literal(char: str) -> str:
    return _char(ord(char)) if char < " " or char == "\x7f" else re.escape(char)


def _in_set(char: str) -> str:
    """`char` inside `[…]`: also the ones that mean something there to the `regex` module, or will to `re`."""
    return "\\" + char if char in "\\[]^-&~|" else char


def _ranges(ranges: tuple[tuple[int, int], ...], negated: bool = False) -> str:
    if negated:
        start, rest = 0, []
        for low, high in ranges:
            rest.append((start, low - 1))
            start = high + 1
        ranges = tuple(rest) + ((start, 0x10FFFF),)
    return "".join(_char(low) if low == high else _char(low) + "-" + _char(high) for low, high in ranges)


def _raw(ranges: tuple[tuple[int, int], ...]) -> str:
    return "".join(chr(low) if low == high else chr(low) + "-" + chr(high) for low, high in ranges)


_WORD = _raw(_WORD_RANGES)  # letters and marks only, nothing to escape
_NOT_WORD = _ranges(_WORD_RANGES, negated=True)
_EXTEND = _raw(_EXTEND_RANGES)
_SPACE = "\\t-\\r \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000"  # Python's `\s` has \x1c-\\x1f too
_CLASSES = {"s": "[%s]" % _SPACE, "S": "[\\S\\x1c-\\x1f]", "w": "[%s]" % _WORD, "W": "[^%s]" % _WORD, "d": "\\d", "D": "\\D"}
_CLASSES_IN_SET = {"s": _SPACE, "S": "\\S\\x1c-\\x1f", "w": _WORD, "W": _NOT_WORD, "d": "\\d", "D": "\\D"}


def _word_border() -> str:
    """`\\b` for `re`: the word character in front may have up to three marks or format characters behind it."""
    before = "(?<=[%s])(?<![%s])" % (_WORD, _EXTEND)
    for count in (2, 1, 0):
        inner = "(?<=(?![%s])[%s][\\s\\S]{%d})" % (_EXTEND, _WORD, count + 1)
        further = inner if count == 2 else "%s|(?<=[%s][\\s\\S]{%d})(?:%s)" % (inner, _EXTEND, count + 1, further)
    before = "(?:%s|(?<=[%s])(?:%s))" % (before, _EXTEND, further)
    return "(?-i:(?![%s])(?:(?=[%s])(?!%s)|(?![%s])%s))" % (_EXTEND, _WORD, before, _WORD, before)


_BORDER = _word_border()
_MODULE_CLASSES = ((_SPACE, "\\s"), (_WORD, "\\p{Alphabetic}\\p{M}\\p{Nd}\\p{Pc}\\u200c\\u200d"), (_EXTEND, "\\p{Grapheme_Extend}\\p{Cf}"))


def for_regex_module(text: str) -> str:
    """The same translated pattern, with the long tables as the properties they are: the `regex` module walks through a table range by range."""
    for table, properties in _MODULE_CLASSES:
        text = text.replace(table, properties)
    return text


class _Level:
    """One open group: which inline flags hold in it, and the scoped groups opened for them."""

    def __init__(self, parent: "_Level | None" = None, look_behind: bool = False) -> None:
        self.ignore_case = bool(parent and parent.ignore_case)
        self.dot_all = bool(parent and parent.dot_all)
        self.multi_line = bool(parent and parent.multi_line)
        self.unix_lines = bool(parent and parent.unix_lines)
        self.comments = bool(parent and parent.comments)
        self.word = bool(parent and parent.word)
        self.look_behind = look_behind or bool(parent and parent.look_behind)
        self.look_around = False  # this group is `(?=`, `(?!`, `(?<=` or `(?<!`
        self.scopes: list[str] = []
        self.number = 0  # of the capturing group this is

    def switch(self, on: str, off: str) -> str:
        """Everything but `i` and `s` is written out by the translator, so only these reach Python."""
        for letters, value in ((on, True), (off, False)):
            for letter, name in (("i", "ignore_case"), ("s", "dot_all"), ("m", "multi_line"), ("d", "unix_lines"), ("x", "comments"), ("w", "word")):
                if letter in letters:
                    setattr(self, name, value)
        kept, dropped = ("".join(sorted(set(letters) & set("is"))) for letters in (on, off))
        return kept + ("-" + dropped if dropped else "")


class _Set:
    """`[…]` as it was written: unions of members, joined by `&&` / `--` from left to right."""

    def __init__(self) -> None:
        self.negated = False
        self.unions: list[tuple[str, list[Any]]] = [("", [])]

    def add(self, member: Any) -> None:
        self.unions[-1][1].append(member)

    def plain(self) -> str | None:
        """The members as the inside of one ordinary set; `None` when there is no such set."""
        if len(self.unions) > 1:
            return None
        parts = [member if isinstance(member, str) else None if member.negated else member.plain() for member in self.unions[0][1]]
        return None if None in parts else "".join(parts)  # type: ignore[arg-type]

    def text(self, ignore_case: bool = False) -> str:
        """One character of the set.  What an ordinary set cannot say is said with alternatives and looks ahead."""
        plain = self.plain()
        if plain is not None:
            for name in "ws":
                if _CLASSES_IN_SET[name] in plain and _CLASSES_IN_SET[name.upper()] in plain:
                    plain = "\\s\\S"  # `[\\s\\S]`, everything
            if not ignore_case or _WORD not in plain and _NOT_WORD not in plain:
                return "[%s%s]" % ("^" if self.negated else "", plain)
            # Python looks up the other case of every character of a table, one by one; the tables have both cases already
            rest = plain.replace(_WORD, "").replace(_NOT_WORD, "")
            if not any(char.isalpha() for char in rest.replace("\\d", "")):
                return "(?-i:[%s%s])" % ("^" if self.negated else "", plain)
            whole = "(?:(?-i:[%s])|[%s])" % ("".join(table for table in (_WORD, _NOT_WORD) if table in plain), rest)
            return "(?:(?!%s)[\\s\\S])" % whole if self.negated else whole
        whole = ""
        for operator, members in self.unions:
            union = self._union(members, ignore_case)
            whole = "(?:(?%s%s)%s)" % ("=" if operator == "&&" else "!", union, whole) if operator else union
        return "(?:(?!%s)[\\s\\S])" % whole if self.negated else whole

    @staticmethod
    def _union(members: list[Any], ignore_case: bool) -> str:
        plain = _Set()
        plain.unions = [("", [member for member in members if isinstance(member, str)])]
        parts = ([plain.text(ignore_case)] if plain.unions[0][1] else []) + [member.text(ignore_case) for member in members if not isinstance(member, str)]
        return parts[0] if len(parts) == 1 else "(?:%s)" % "|".join(parts)


class _Translator:
    def __init__(self, pattern: str, flags: int = 0) -> None:
        self.source = pattern
        self.at = 0
        self.out: list[str] = []
        self.levels = [_Level()]
        self.levels[0].switch("".join(letter for letter, flag in (("i", re.I), ("s", re.S), ("m", re.M), ("x", re.X)) if flags & flag), "")
        self.needs_regex = False  # only the `regex` module has it
        self.repeatable = False  # what was read last can be followed by `*`
        self.anchor = False  # that was `^` or `$`: ICU repeats it, Python only in a group
        self.groups = 0
        self.names: dict[str, int] = {}
        self.highest_reference = 0
        self.may_prefer_nothing = False  # an alternation or a lazy repeat: an empty match can come before a longer one

    def wrong(self, message: str) -> re.error:
        return re.error(message, self.source, min(self.at, len(self.source)))

    def not_judged(self, message: str) -> NotJudged:
        return NotJudged(message, self.source, min(self.at, len(self.source)))

    def put(self, text: str, repeatable: bool) -> None:
        self.out.append(text)
        self.repeatable = repeatable
        self.anchor = False

    def run(self) -> str:
        source, length = self.source, len(self.source)
        while self.at < length:
            char, level = source[self.at], self.levels[-1]
            if level.comments and char in _SPACE_IN_COMMENTS:
                self.at += 1
            elif level.comments and char == "#":
                while self.at < length and source[self.at] not in "\n\r\x85\u2028\u2029":
                    self.at += 1
            elif char == "\\":
                self._escape()
            elif char == "[":
                self.at += 1
                self.put(self._set().text(level.ignore_case), True)
            elif char == "(":
                self._open()
            elif char == ")":
                if len(self.levels) == 1:
                    raise self.wrong("unbalanced parenthesis")
                self.put(")" * len(level.scopes) + ")", not level.look_around)  # ICU refuses a repeated lookaround
                self.levels.pop()
                self.at += 1
            elif char == "|":
                self.may_prefer_nothing = True
                self.put(")" * len(level.scopes) + "|" + "".join(level.scopes), False)
                self.at += 1
            elif char == ".":
                self.at += 1
                self._dot(level)
            elif char in "*+?{":
                anchor = len(self.out) - 1 if self.anchor else -1
                repeat = self._repeat()
                if anchor >= 0:
                    if repeat.endswith("+") and len(repeat) > 1:
                        raise self.not_judged("a start or end repeated without giving back")
                    self.out[anchor] = "(?:%s)" % self.out[anchor]
                self.out.append(repeat)
            elif char == "}":
                raise self.wrong("} without {")
            else:
                self.at += 1
                if char == "^":
                    self.put("^" if not level.multi_line else "(?:^|(?<=\\n))" if level.unix_lines else _AT_LINE_START, False)
                elif char == "$" and level.unix_lines:
                    self.put("(?=\\n|\\Z)" if level.multi_line else "(?=\\n?\\Z)", False)
                elif char == "$":
                    self.put(_AT_LINE_END if level.multi_line else _AT_THE_END, False)
                elif level.ignore_case and char in "sSßẞİ":
                    self._folded(char)
                else:
                    self.put(_literal(char), True)
                if char in "^$":
                    self.repeatable = self.anchor = True
        if len(self.levels) > 1:
            raise self.wrong("missing ), unterminated subpattern")
        if self.highest_reference > self.groups:
            raise self.wrong("invalid group reference")
        self.out.append(")" * len(self.levels[0].scopes))
        return "".join(self.out)

    def _folded(self, char: str) -> None:
        """The letters whose other case is two letters: with `(?i)` ICU takes `ss` and `ß` for the same."""
        if char == "İ":
            self.put("(?-i:İ)", True)
        elif char in "ßẞ":
            self.put("(?:[ßẞ]|ss)", True)
        elif self.source[self.at:self.at + 1] in ("s", "S") and self.source[self.at + 1:self.at + 2] not in ("*", "+", "?", "{"):
            self.at += 1
            self.put("(?:ss|[ßẞ])", True)
        else:
            self.put(char, True)

    # -- repeats and the dot ---------------------------------------------------------------------------
    def _repeat(self) -> str:
        """The `*`, `+?`, `{2,}+` … at the cursor.  A brace that is none of these is an error in ICU, not a character."""
        source, start = self.source, self.at
        interval = _INTERVAL.match(source, start)
        if source[start] == "{" and not interval:
            raise self.wrong("{ is not a repeat count")
        if not self.repeatable:
            raise self.wrong("multiple repeat" if start and source[start - 1] in "*+?}" else "nothing to repeat")
        self.at = interval.end() if interval else start + 1
        unlimited = source[start] in "*+" or bool(interval and interval.group(2) and not interval.group(3))
        if self.levels[-1].look_behind and unlimited:
            raise self.wrong("look-behind without an upper limit")
        if interval and max(int(interval.group(1)), int(interval.group(3) or 0)) > 0x7FFFFFFF:
            raise self.wrong("repeat count too big")
        if interval and interval.group(3) and int(interval.group(3)) < int(interval.group(1)):
            raise self.wrong("min repeat greater than max repeat")
        if source[self.at:self.at + 1] in ("+", "?"):
            self.may_prefer_nothing = self.may_prefer_nothing or source[self.at] == "?"
            self.needs_regex = self.needs_regex or source[self.at] == "+" and sys.version_info < (3, 11)
            self.at += 1
        self.repeatable = self.anchor = False
        return source[start:self.at]

    def _dot(self, level: _Level) -> None:
        if not level.dot_all:
            self.put("[^\\n]" if level.unix_lines else "[^%s]" % _ENDS, True)
            if self.source[self.at:self.at + 1] in ("*", "+") and self.source[self.at + 1:self.at + 2] == "$" and sys.version_info >= (3, 11) and (
                    not level.comments and self.source[self.at + 2:self.at + 3] not in ("*", "+", "?", "{")):  # a `$` that may be left out
                self.out.append(self._repeat() + "+")  # nothing shorter is followed by the end of a line: no need to try
            return
        # `(?s).` takes `\r\n` in one bite.  A repeated dot stays a dot, which is much faster: it only must not stop between the two,
        # and it cannot when the pattern goes on with some other character or is over.
        self.repeatable = True
        if self.source[self.at:self.at + 1] not in ("*", "+"):
            self.put("(?:[^\\r]|\\r\\n|\\r(?!\\n))", True)
            return
        repeat = self._repeat()
        after = self.source[self.at:self.at + 1]
        if repeat in ("*", "+") and not after or after and after not in _META + "\n" and not level.comments:
            self.out.append("." + repeat)
        elif repeat.endswith("?"):
            self.out.append("(?:%s.+?%s)" % ("|" if repeat[0] == "*" else "", _NOT_INSIDE_CRLF))
        elif len(repeat) == 2:
            self.out.append("." + repeat)  # `.*+` always runs to the end
        else:
            self.out.append("(?:.+%s%s)" % (_NOT_INSIDE_CRLF, "|" if repeat == "*" else ""))

    # -- groups ----------------------------------------------------------------------------------------
    def _open(self) -> None:
        rest = self.source[self.at:self.at + 80]
        level = self.levels[-1]
        if not rest.startswith("(?"):
            self._push("(", 1, captures=True)
        elif rest.startswith("(?#"):
            end = self.source.find(")", self.at)
            if end < 0:
                raise self.wrong("missing ), unterminated comment")
            self.at = end + 1
        elif rest.startswith(("(?<=", "(?<!")):
            self._push(rest[:4], 4, look_behind=True)
            self.levels[-1].look_around = True
        elif rest.startswith("(?<"):
            name = _GROUP_NAME.match(self.source, self.at + 3)
            if not name or self.source[name.end():name.end() + 1] != ">":
                raise self.wrong("bad character in group name")
            if name.group(0) in self.names:
                raise self.wrong("redefinition of group name")
            self._push("(?P<%s>" % name.group(0), len(name.group(0)) + 4, captures=True)
            self.names[name.group(0)] = self.groups
        elif rest.startswith("(?P"):
            raise self.wrong("(?P is Python syntax")
        elif rest.startswith(("(?=", "(?!", "(?>")):
            self.needs_regex = self.needs_regex or rest[2] == ">" and sys.version_info < (3, 11)
            self._push(rest[:3], 3)
            self.levels[-1].look_around = rest[2] != ">"
        else:
            found = _FLAGS.match(rest)
            if not found or (set(found.group(1)) | set(found.group(2) or "")) - set("idmsuwx"):
                raise self.wrong("unknown extension")
            on, off = found.group(1), found.group(2) or ""
            if found.group(3) == ":":
                self._push("", found.end())
                self.out.append("(?%s:" % self.levels[-1].switch(on, off))
                return
            flags = level.switch(on, off)
            self.at += found.end()
            self.repeatable = self.anchor = False
            if self.at == found.end() and flags and "-" not in flags:
                self.out.append("(?%s)" % flags)
            elif flags:
                level.scopes.append("(?%s:" % flags)
                self.out.append(level.scopes[-1])

    def _push(self, text: str, length: int, look_behind: bool = False, captures: bool = False) -> None:
        self.levels.append(_Level(self.levels[-1], look_behind))
        self.put(text, False)
        self.at += length
        if captures:
            self.groups += 1
            self.levels[-1].number = self.groups

    # -- escapes ---------------------------------------------------------------------------------------
    def _code(self) -> int | None:
        """The character a `\\x41`, `\\x{4e00}`, `\\u4e00`, `\\071`, `\\cA`, `\\e` or `\\N{…}` at the cursor stands for; the cursor goes behind it."""
        source, start = self.source, self.at
        kind = source[start + 1:start + 2]
        if not kind:
            raise self.wrong("bad escape (end of pattern)")
        if kind in "xuU":
            found = _HEX.match(source, start)
            if not found:
                raise self.wrong("bad escape \\" + kind)
            code = int(next(part for part in found.groups() if part), 16)
            self.at = found.end()
            if 0xD800 <= code < 0xDC00:  # `\uD83D\uDE00` is one character
                low = _HEX.match(source, self.at)
                if low and low.group(3) and 0xDC00 <= int(low.group(3), 16) < 0xE000:
                    code = 0x10000 + ((code - 0xD800) << 10) + int(low.group(3), 16) - 0xDC00
                    self.at = low.end()
            if code > 0x10FFFF:
                raise self.wrong("bad escape \\x")
            return code
        if kind == "0":
            digits = re.compile("[0-3][0-7]{0,2}|[4-7][0-7]?").match(source, start + 2)  # at most 0377
            if not digits:
                raise self.wrong("bad escape \\0")
            self.at = digits.end()
            return int(digits.group(0), 8)
        if kind == "e":
            self.at += 2
            return 0x1B
        if kind == "c":
            if start + 2 >= len(source):
                raise self.wrong("bad escape \\c")
            self.at += 3
            return ord(source[start + 2]) & 0x1F
        if kind == "N":
            name = re.compile(r"\{([^}]*)\}").match(source, start + 2)
            if not name:
                raise self.wrong("bad escape \\N")
            try:
                code = ord(unicodedata.lookup(name.group(1)))
            except (KeyError, TypeError):
                raise self.not_judged("unknown character name") from None
            self.at = name.end()
            return code
        return None

    def _escape(self) -> None:
        source = self.source
        code = self._code()
        if code is not None:
            self.put(_char(code), True)
            return
        kind = source[self.at + 1]
        self.at += 2
        if kind == "Q":
            end = source.find("\\E", self.at)
            literal = source[self.at:] if end < 0 else source[self.at:end]
            self.at = len(source) if end < 0 else end + 2
            if literal:
                self.put("".join(_literal(char) for char in literal), True)
        elif kind in "bB" and self.levels[-1].word:
            raise self.not_judged("word borders of (?w)")
        elif kind in "bB":
            self.put(_BORDER if kind == "b" else "(?!%s)" % _BORDER, False)
        elif kind in "wW" and self.levels[-1].ignore_case:
            self.put("(?-i:%s)" % _CLASSES[kind], True)
        elif kind in _CLASSES:
            self.put(_CLASSES[kind], True)
        elif kind in _SAME_ESCAPES:
            self.put("\\" + kind, kind != "A")
        elif kind in _OTHER_ESCAPES:
            self.needs_regex = True
            self.put("\\" + kind, kind == "X")
        elif kind in "hHvV":
            self.put("[%s]" % _ranges(_HORIZONTAL if kind in "hH" else _VERTICAL, kind in "HV"), True)
        elif kind in "pP":
            self.put(self._property(kind), True)
        elif kind == "R":
            self.put("(?:\\r\\n|%s|[%s]|\\r(?!\\n))" % ("\\n", _ENDS_BUT_LF.replace("\\r", "")), True)
        elif kind == "z":
            self.put("\\Z", False)
        elif kind == "Z":
            self.put(_AT_THE_END, False)
        elif kind == "k":
            name = re.compile(r"<([A-Za-z][A-Za-z0-9]*)>").match(source, self.at)
            if not name or name.group(1) not in self.names:
                raise self.wrong("unknown group name")
            self.at = name.end()
            self.put("(?P=%s)" % name.group(1), True)
        elif kind in "123456789":
            self._reference(int(kind))
        else:
            self.put(_literal(kind), True)  # ICU: any other letter is itself, `\y` is a y

    def _reference(self, number: int) -> None:
        """`\\12` is group 12 only when that many are open by now, else group 1 and a 2."""
        while number < self.groups and self.source[self.at:self.at + 1].isdecimal() and self.source[self.at].isascii():
            number = number * 10 + int(self.source[self.at])
            self.at += 1
        self.highest_reference = max(self.highest_reference, number)
        if number > self.groups:  # one that comes later has matched nothing yet
            if len(self.levels) > 1:
                raise self.not_judged("reference to a later group")
            self.put("(?!)", True)
        else:
            if any(level.number == number for level in self.levels):
                raise self.not_judged("reference to an open group")
            self.put("(?:\\%d)" % number, True)

    def _property(self, kind: str) -> str:
        found = re.compile(r"\{\s*([^}^][^}]*?)\s*\}").match(self.source, self.at)
        if not found:  # `\pL` without braces, `\p{^L}`
            raise self.wrong("bad escape \\" + kind)
        self.needs_regex = True
        self.at = found.end()
        name = found.group(1)
        plain = re.sub(r"[\s_-]", "", name).lower()
        if self.levels[-1].ignore_case and _CASED_PROPERTY.fullmatch(plain):
            raise self.not_judged("a property of one case with (?i)")
        if "&" in name:
            raise self.wrong("bad escape \\p, unknown property")
        if plain == "javalowercase":
            name = "Ll"
        elif _regex is not None and not _known_property(name):
            if plain.startswith("is") and _known_property(plain[2:]):
                name = plain[2:]
            elif plain.startswith("java") or not plain.isascii() or not plain.isalnum():
                raise self.not_judged("unknown property")
            else:
                raise self.wrong("bad escape \\p, unknown property")
        return "\\%s{%s}" % (kind, name)

    # -- sets ------------------------------------------------------------------------------------------
    def _set(self) -> _Set:
        """The set whose `[` was just read.  A bare `[` inside starts a set of its own; `&&` and `--` join what is left and right of them."""
        source, length = self.source, len(self.source)
        made = _Set()
        if source.startswith("^", self.at):
            made.negated = True
            self.at += 1
        elif source.startswith(":", self.at):
            posix = self._posix()
            if posix is not None:
                return posix
        start, last, low = self.at, "", ""  # last: "" at the start, "literal", "class", "set" (`[…]`, `\p{…}`), "operator"
        while self.at < length:
            char = source[self.at]
            if self.levels[-1].comments and (char in _SPACE_IN_COMMENTS or char == "#"):
                raise self.not_judged("a space in a set with (?x)")
            if char == "]" and self.at > start:
                if last == "operator":
                    raise self.wrong("bad character set, nothing after the operator")
                self.at += 1
                return made
            if char == "[":
                self.at += 1
                made.add(self._set())
                last = "set"
                continue
            if char in "&-":
                double = source.startswith(char * 2, self.at)
                if double and last in ("", "operator"):
                    raise self.wrong("bad character set, nothing before the operator") if not last else self.not_judged("two operators in a set")
                if double:
                    made.unions.append((char * 2, []))
                    self.at += 2
                    last = "operator"
                    continue
                after = source[self.at + 1:self.at + 2]
                if after == "[" and last == "set" and char == "-" and len(made.unions) == len(made.unions[0][1]) == 1:
                    self.at += 2  # `[\p{L}-[a-z]]`, the same as `--`
                    made.unions.append(("--", [self._set()]))
                    if not source.startswith("]", self.at):
                        raise self.not_judged("more behind a difference of sets")
                    continue
                if after == "[" and last:
                    raise self.not_judged("single operator before a set")
                if char == "-" and last == "literal" and after not in ("]", ""):
                    self.at += 1
                    self._range(made, low)
                    last = "class"
                    continue
                if last == "operator":
                    raise self.not_judged("sign after an operator in a set")
            if char == "^" and last == "operator":
                raise self.not_judged("sign after an operator in a set")
            member, last = self._member()
            low = member
            made.add(member)
        raise self.wrong("unterminated character set")

    def _member(self) -> tuple[str, str]:
        """One character or class of a set: its text, and "literal" / "class" / "set"."""
        char = self.source[self.at]
        if char != "\\":
            self.at += 1
            return _in_set(char), "literal"
        code = self._code()
        if code is not None:
            return _char(code), "literal"
        kind = self.source[self.at + 1]
        self.at += 2
        if kind in "hHvV":
            return _ranges(_HORIZONTAL if kind in "hH" else _VERTICAL, kind in "HV"), "class"
        if kind in _CLASSES_IN_SET:
            return _CLASSES_IN_SET[kind], "class"
        if kind in "pP":
            return self._property(kind), "set"
        if kind in "nrtfa":
            return "\\" + kind, "literal"
        if kind in "QE":
            raise self.not_judged("escape inside a set")
        return _in_set(kind), "literal"

    def _range(self, made: _Set, low: str) -> None:
        high, kind = self._member()
        if kind == "class":
            raise self.wrong("bad character range")
        if kind == "set":
            raise self.not_judged("range up to a property")
        if _unescaped(low) > _unescaped(high):
            raise self.wrong("bad character range")
        made.unions[-1][1][-1] = low + "-" + high

    def _posix(self) -> _Set | None:
        """`[:alpha:]`, with the cursor at the first `:`; `None` when this is an ordinary set that begins with a colon."""
        source = self.source
        end = source.find(":", self.at + 2)
        if end < 0 or source[end + 1:end + 2] != "]" or "\\" in source[self.at:end]:
            return None
        name = source[self.at + 1:end]
        made = _Set()
        made.negated = name.startswith("^")
        name = name.lstrip("^").strip().lower()
        members = _POSIX.get(name)
        if members is None:  # any property, unless the engines disagree about what it holds
            if name in ("graph", "print", "word", "blank", "xdigit", "cntrl") or _regex is None or not name.isalpha() or not _known_property(name):
                raise self.not_judged("[:name:]")
            members = "\\p{%s}" % name
        self.needs_regex = self.needs_regex or "\\p" in members
        made.add(_CLASSES_IN_SET.get(members, members))
        self.at = end + 2
        return made


def _unescaped(text: str) -> str:
    """The character `_in_set` / `_char` / `\\n` stands for."""
    if len(text) == 1:
        return text
    if text[1] in "xuU":
        return chr(int(text[2:], 16))
    return {"n": "\n", "r": "\r", "t": "\t", "f": "\x0c", "a": "\x07"}.get(text[1], text[1])


@functools.lru_cache(maxsize=256)
def _known_property(name: str) -> bool:
    try:
        _regex.compile("\\p{%s}" % name)
    except _regex.error:
        return False
    return True


class Stepping:
    """A pattern that can prefer an empty match to a longer one at the same place (`^|\\s`, `()|a`).  After an empty match ICU goes on one
    character further; Python looks for a longer one at the same place first.  Everything but `finditer` and `sub` is the pattern itself."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def finditer(self, text: str, **options: Any) -> Iterator[Any]:
        at, end = 0, time.monotonic() + options.get("timeout", 0)
        while at <= len(text):
            if "timeout" in options:  # for all the searches together
                options["timeout"] = max(0.001, end - time.monotonic())
            match = self.inner.search(text, at, **options)
            if match is None:
                return
            yield match
            at = match.end() if match.end() > match.start() else match.end() + 1

    def sub(self, replacer: Any, text: str, count: int = 0, **options: Any) -> str:
        out, at = [], 0
        for number, match in enumerate(self.finditer(text, **options), start=1):
            out += [text[at:match.start()], replacer(match) if callable(replacer) else match.expand(replacer)]
            at = match.end()
            if number == count:
                break
        return "".join(out) + text[at:]


def _as_icu_steps(compiled: Any, text: str, flags: int) -> Any:
    if isinstance(compiled, re.Pattern) and _sre.parse(text, flags).getwidth()[0]:
        return compiled  # it never matches nothing
    return Stepping(compiled)


@functools.lru_cache(maxsize=512)
def _compiled(pattern: str, flags: int) -> Any:
    translator = _Translator(pattern, flags)
    text = translator.run()
    flags &= ~(re.M | re.X)  # written out in `text`
    compiled = None
    if not translator.needs_regex:
        try:
            compiled = re.compile(text, flags)
        except re.error:
            pass  # e.g. a look-behind of several lengths
    if compiled is None:
        if _regex is None:
            raise NotJudged("needs the regex module", pattern)
        try:
            compiled = _regex.compile(for_regex_module(text), flags | _regex.VERSION0)
        except _regex.error as error:
            raise NotJudged(str(error.msg), pattern, error.pos) from None
    return _as_icu_steps(compiled, text, flags) if translator.may_prefer_nothing else compiled


def compile(pattern: str, flags: int = 0) -> Any:  # noqa: A001 - used as `icu_regex.compile`
    """A compiled pattern (`re.Pattern`, one of the `regex` module, or `Stepping`) that matches what the App's would. `flags` are `re.I` / `re.M` / `re.S`."""
    try:
        return _compiled(pattern, int(flags))
    except (OverflowError, RecursionError) as error:
        raise NotJudged(str(error), pattern) from None
