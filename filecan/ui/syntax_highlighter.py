import re
from PyQt6.QtGui import QSyntaxHighlighter, QTextCharFormat, QColor, QFont
from PyQt6.QtCore import QRegularExpression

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
        self._init_styles()
        self._build_rules()

    def set_palette(self, is_dark: bool):
        self.is_dark = is_dark
        self._init_styles()
        self._build_rules()
        self.rehighlight()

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
        self._comment_rules = []
        self._string_rules = []
        ext = self.file_extension
        self.current_lang = "generic"

        # Keywords by language family
        keywords = []
        types = []
        comment_chars = ["#"]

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
            # SBATCH / PBS directives highlighting (handled at comment priority so `#` does not overwrite it)
            self._comment_rules.append((
                QRegularExpression(r"#SBATCH[^\n]*|#PBS[^\n]*"),
                self.fmt_directive
            ))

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
            comment_chars = ["!", "c", "C"]

        elif ext in ("json", "yaml", "yml"):
            self.current_lang = "json_yaml"
            keywords = ["true", "false", "null"]
            comment_chars = ["#"]

        else:
            # General script fallback
            keywords = ["if", "else", "for", "while", "return", "function", "class", "import"]
            comment_chars = ["#", "//"]

        # 1. Keywords
        for kw in keywords:
            pattern = QRegularExpression(rf"\b{kw}\b", QRegularExpression.PatternOption.CaseInsensitiveOption if ext.startswith("f") else QRegularExpression.PatternOption.NoPatternOption)
            self.highlighting_rules.append((pattern, self.fmt_keyword))

        # 2. Types / Literals
        for t in types:
            pattern = QRegularExpression(rf"\b{t}\b")
            self.highlighting_rules.append((pattern, self.fmt_type))

        # 3. Numeric values
        self.highlighting_rules.append((
            QRegularExpression(r"\b[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?\b"),
            self.fmt_number
        ))

        # 4. String literals (double and single quotes)
        self._string_rules.append((
            QRegularExpression(r'"[^"\\]*(\\.[^"\\]*)*"'),
            self.fmt_string
        ))
        self._string_rules.append((
            QRegularExpression(r"'[^'\\]*(\\.[^'\\]*)*'"),
            self.fmt_string
        ))

        # 5. Comments
        seen_c = set()
        for c in comment_chars:
            if c in ("#", "!"):
                self._comment_rules.append((
                    QRegularExpression(rf"{c}[^\n]*"),
                    self.fmt_comment
                ))
            elif c == "//":
                self._comment_rules.append((
                    QRegularExpression(r"//[^\n]*"),
                    self.fmt_comment
                ))
            elif c in ("c", "C") and "col0_c" not in seen_c:
                seen_c.add("col0_c")
                self._comment_rules.append((
                    QRegularExpression(r"^[cC*][^\n]*"),
                    self.fmt_comment
                ))

    def highlightBlock(self, text):
        for pattern, fmt in self.highlighting_rules:
            match_iterator = pattern.globalMatch(text)
            while match_iterator.hasNext():
                match = match_iterator.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), fmt)

        # Resolve strings vs single-line comments left-to-right so neither corrupts the other
        pos = 0
        n = len(text)
        while pos < n:
            best_start = n
            best_len = 0
            best_fmt = None
            is_comment = False
            for pattern, fmt in self._string_rules:
                m = pattern.match(text, pos)
                if m.hasMatch() and m.capturedStart() < best_start:
                    best_start = m.capturedStart()
                    best_len = m.capturedLength()
                    best_fmt = fmt
                    is_comment = False
            for pattern, fmt in self._comment_rules:
                m = pattern.match(text, pos)
                if m.hasMatch():
                    ms = m.capturedStart()
                    if ms < best_start or (ms == best_start and fmt is self.fmt_directive):
                        best_start = ms
                        best_len = m.capturedLength()
                        best_fmt = fmt
                        is_comment = True
            if best_fmt is None or best_len <= 0:
                break
            self.setFormat(best_start, best_len, best_fmt)
            if is_comment:
                break
            pos = best_start + best_len
