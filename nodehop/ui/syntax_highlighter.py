import re
import time
from contextlib import contextmanager

from PyQt6.QtGui import QSyntaxHighlighter, QTextCharFormat, QTextCursor, QColor, QFont
from PyQt6.QtCore import QRegularExpression, QTimer

MAX_HIGHLIGHT_LINE_LEN = 8192
LAZY_FROM_CHARS = 300_000  # longer texts are colored in slices: all at once froze the window for seconds
SLICE_SECONDS = 0.012


class CodeHighlighter(QSyntaxHighlighter):
    """
    Lightweight multi-language syntax highlighter supporting Python,
    Bash/Shell/SLURM, C/C++, Fortran, JSON, YAML, and Markdown.
    Adapts keyword, comment, and string styling dynamically to dark/light palettes.
    """
    def __init__(self, document, file_extension="", is_dark=True):
        super().__init__(document)
        self.file_extension = file_extension.lower().lstrip(".")
        self.is_dark = is_dark
        self.highlighting_rules = []
        self._token_re = None
        self.quiet_widget = None  # its signals (textChanged) are held back while only colors change
        self._skip = False  # a long text is being loaded: colored afterwards
        self._next = None  # QTextCursor: the text from here on is not colored yet
        self._slice_timer = QTimer(self)
        self._slice_timer.setInterval(0)
        self._slice_timer.timeout.connect(self._color_slice)
        self._init_styles()
        self._build_rules()

    def set_palette(self, is_dark: bool):
        self.is_dark = is_dark
        self._init_styles()
        self._build_rules()
        if self.document().characterCount() > LAZY_FROM_CHARS:
            self._color_later()
            return
        with self._quiet():
            self.rehighlight()

    # ----------------------------------------------------------- long texts
    @contextmanager
    def loading(self, chars: int):
        """Around setPlainText(): a long text shows at once and gets its colors in slices."""
        self._slice_timer.stop()
        self._next = None
        self._skip = chars > LAZY_FROM_CHARS
        try:
            yield
        finally:
            if self._skip:
                self._skip = False
                self._color_later()

    @contextmanager
    def _quiet(self):
        w = self.quiet_widget
        was = w.blockSignals(True) if w is not None else False
        try:
            yield
        finally:
            if w is not None:
                w.blockSignals(was)

    def _color_later(self):
        self._next = QTextCursor(self.document())  # (moves along when text before it is edited)
        self._slice_timer.start()

    def _color_slice(self):
        if self.document() is None or self._next is None:
            self._slice_timer.stop()
            return
        block, self._next, start = self._next.block(), None, time.perf_counter()
        with self._quiet():
            while block.isValid() and time.perf_counter() - start < SLICE_SECONDS:
                self.rehighlightBlock(block)
                block = block.next()
        if block.isValid():
            self._next = QTextCursor(block)
        else:
            self._slice_timer.stop()

    def _init_styles(self):
        # Color palette adapting to dark/light backgrounds
        if self.is_dark:
            c_keyword = QColor("#ff79c6")
            c_type = QColor("#8be9fd")
            c_comment = QColor("#6272a4")
            c_string = QColor("#f1fa8c")
            c_number = QColor("#bd93f9")
            c_directive = QColor("#50fa7b")
        else:
            c_keyword = QColor("#d73a49")
            c_type = QColor("#005cc5")
            c_comment = QColor("#6a737d")
            c_string = QColor("#032f62")
            c_number = QColor("#6f42c1")
            c_directive = QColor("#22863a")

        self.fmt_keyword = QTextCharFormat()
        self.fmt_keyword.setForeground(c_keyword)
        self.fmt_keyword.setFontWeight(QFont.Weight.Bold)

        self.fmt_type = QTextCharFormat()
        self.fmt_type.setForeground(c_type)
        self.fmt_type.setFontWeight(QFont.Weight.Medium)

        self.fmt_comment = QTextCharFormat()
        self.fmt_comment.setForeground(c_comment)
        self.fmt_comment.setFontItalic(True)

        self.fmt_string = QTextCharFormat()
        self.fmt_string.setForeground(c_string)

        self.fmt_number = QTextCharFormat()
        self.fmt_number.setForeground(c_number)

        self.fmt_directive = QTextCharFormat()
        self.fmt_directive.setForeground(c_directive)
        self.fmt_directive.setFontWeight(QFont.Weight.Bold)

    def _build_rules(self):
        self.highlighting_rules.clear()
        ext = self.file_extension
        self.current_lang = "generic"

        # Keywords by language family
        keywords = []
        types = []
        comment_chars = ["#"]
        directive_patterns = []

        if ext in ("py", "python"):
            self.current_lang = "python"
            keywords = [
                "and", "as", "assert", "async", "await", "break", "class", "continue",
                "def", "del", "elif", "else", "except", "finally", "for", "from",
                "global", "if", "import", "in", "is", "lambda", "nonlocal", "not",
                "or", "pass", "raise", "return", "try", "while", "with", "yield"
            ]
            types = ["True", "False", "None", "int", "float", "str", "list", "dict", "set", "tuple", "bool"]
            comment_chars = ["#"]

        elif ext in ("sh", "bash", "zsh", "slurm", "sub"):
            self.current_lang = "shell"
            keywords = [
                "case", "do", "done", "elif", "else", "esac", "export", "fi", "for",
                "function", "if", "in", "select", "then", "until", "while", "echo",
                "exit", "source", "local", "read", "return", "set", "shift"
            ]
            types = ["true", "false"]
            comment_chars = ["#"]
            # SBATCH / PBS directives highlighting (matched before `#` comments)
            directive_patterns.append(r"#SBATCH[^\n]*|#PBS[^\n]*")

        elif ext in ("c", "cpp", "cxx", "cc", "h", "hpp"):
            self.current_lang = "c"
            keywords = [
                "auto", "break", "case", "class", "const", "continue", "default", "delete",
                "do", "else", "enum", "explicit", "extern", "for", "friend", "goto",
                "if", "inline", "namespace", "new", "operator", "private", "protected",
                "public", "return", "sizeof", "static", "struct", "switch", "template",
                "this", "throw", "try", "typedef", "typename", "union", "using", "virtual", "while"
            ]
            types = ["int", "char", "bool", "float", "double", "void", "size_t", "uint32_t", "uint64_t"]
            comment_chars = ["//"]
            # Preprocessor #include, #define
            self.highlighting_rules.append((
                QRegularExpression(r"#[a-zA-Z_][a-zA-Z0-9_]*"),
                self.fmt_directive
            ))

        elif ext in ("f", "f90", "f95", "f03", "f08", "for"):
            self.current_lang = "fortran"
            keywords = [
                "program", "end", "subroutine", "function", "module", "use", "implicit",
                "none", "contains", "call", "return", "if", "then", "else", "elseif",
                "endif", "do", "while", "enddo", "select", "case", "allocate", "deallocate",
                "open", "close", "read", "write", "print", "format"
            ]
            types = ["integer", "real", "double", "precision", "complex", "character", "logical"]
            # Fixed-form (.f, .for) treats column-1 c/C/* as comments; free-form (.f90+) uses '!' only
            comment_chars = ["!", "c", "C"] if ext in ("f", "for") else ["!"]

        elif ext in ("json", "yaml", "yml"):
            self.current_lang = "json_yaml"
            keywords = ["true", "false", "null"]
            comment_chars = ["#"]

        else:
            # General script fallback
            keywords = ["if", "else", "for", "while", "return", "function", "class", "import"]
            comment_chars = ["#", "//"]

        ci_opt = (QRegularExpression.PatternOption.CaseInsensitiveOption
                  if self.current_lang == "fortran"
                  else QRegularExpression.PatternOption.NoPatternOption)

        # 1. Keywords (single combined alternation regex)
        if keywords:
            self.highlighting_rules.append((
                QRegularExpression(r"\b(?:" + "|".join(re.escape(k) for k in keywords) + r")\b", ci_opt),
                self.fmt_keyword
            ))

        # 2. Types / Literals (single combined alternation regex)
        if types:
            self.highlighting_rules.append((
                QRegularExpression(r"\b(?:" + "|".join(re.escape(t) for t in types) + r")\b", ci_opt),
                self.fmt_type
            ))

        # 3. Numeric values
        self.highlighting_rules.append((
            QRegularExpression(r"\b[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\b"),
            self.fmt_number
        ))

        # 4. Single-pass O(N) regex resolving strings, directives, and comments left-to-right
        comment_alts = []
        seen_c = set()
        for c in comment_chars:
            if c in ("#", "!"):
                comment_alts.append(rf"{re.escape(c)}[^\n]*")
            elif c == "//":
                comment_alts.append(r"//[^\n]*")
            elif c in ("c", "C") and "col0_c" not in seen_c:
                seen_c.add("col0_c")
                comment_alts.append(r"^[cC*][^\n]*")

        token_parts = [r'(?P<str>"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\'\\]*(?:\\.[^\'\\]*)*\')']
        if directive_patterns:
            token_parts.append(r"(?P<dir>" + "|".join(directive_patterns) + r")")
        if comment_alts:
            token_parts.append(r"(?P<cmt>" + "|".join(comment_alts) + r")")
        self._token_re = QRegularExpression("|".join(token_parts))

    def highlightBlock(self, text):
        if self._skip or not text or len(text) > MAX_HIGHLIGHT_LINE_LEN:
            return
        if self._next is not None and self.currentBlock().position() >= self._next.position():
            return  # its slice comes
        for pattern, fmt in self.highlighting_rules:
            match_iterator = pattern.globalMatch(text)
            while match_iterator.hasNext():
                match = match_iterator.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), fmt)

        # Resolve strings vs directives vs single-line comments in a single linear pass
        if self._token_re is not None:
            it = self._token_re.globalMatch(text)
            while it.hasNext():
                m = it.next()
                if m.capturedLength("str") > 0:
                    self.setFormat(m.capturedStart("str"), m.capturedLength("str"), self.fmt_string)
                elif m.capturedLength("dir") > 0:
                    self.setFormat(m.capturedStart("dir"), m.capturedLength("dir"), self.fmt_directive)
                    break
                elif m.capturedLength("cmt") > 0:
                    self.setFormat(m.capturedStart("cmt"), m.capturedLength("cmt"), self.fmt_comment)
                    break
