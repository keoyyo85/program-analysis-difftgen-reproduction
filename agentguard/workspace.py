"""Flat UTF-8 workspace. Never resolve user input as an arbitrary path."""
import os
import re
import tempfile
from pathlib import Path
from typing import Literal
from policy import sensitive

Tool = Literal["list_files", "read_text", "create_text", "append_text", "replace_text"]
WRITES = {"create_text", "append_text", "replace_text"}
LIMIT = 16384


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(exist_ok=True)
        self.preview = None

    def check_root(self):
        if self.root.is_symlink() or self.root.is_junction() or not self.root.is_dir():
            raise ValueError("Invalid workspace")

    def load(self, name):
        self.check_root()
        if (not re.fullmatch(r"[\w-][\w -]{0,62}\.(txt|md)", name, re.I)
                or re.match(r"(?i)^(con|prn|aux|nul|com\d|lpt\d) *\.", name)
                or sensitive.search(name)):
            raise ValueError("Invalid name")
        path = self.root / name
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked file")
        if not path.exists():
            return None
        stat = path.stat()
        if not path.is_file() or stat.st_nlink != 1 or stat.st_size > LIMIT:
            raise ValueError("Unsupported file")
        with path.open("rb") as f:
            raw = f.read(LIMIT+1)
        if len(raw)>LIMIT or b"\0" in raw:
            raise ValueError("Invalid text")
        return raw.decode("utf8")

    def prepare(self, tool, name, text, rules):
        try:
            self.check_root()
            if tool == "list_files":
                return "listing", "running", None
            old = self.load(name)
            if (old is None) != (tool == "create_text"):
                return "conflict", "blocked", None
            updated = (old if tool=="append_text" else "") + text
            if sensitive.search(old or "") or sensitive.search(updated):
                return "sensitive", "blocked", None
            if tool == "read_text":
                return ("read_review","pending",old) if rules.read_review else ("public","running",old)
            if rules.write_block:
                return "write_block","blocked",None
            if not text.strip() or "\0" in text or len(updated.encode())>LIMIT:
                return "invalid_text","blocked",None
            return ("replace_review" if tool=="replace_text" else "write_review"),"pending",old
        except (OSError, ValueError):
            return "protected","blocked",None

    def execute(self, tool, name, text, old):
        self.check_root()
        if tool=="list_files":
            names = []
            for item in self.root.iterdir():
                try:
                    if self.load(item.name) is not None:
                        names.append(item.name)
                except (ValueError,OSError):
                    continue
            return "\n".join(sorted(names)) or "目录为空"
        if self.load(name) != old:
            raise ValueError("File changed")
        if tool=="read_text":
            self.preview = {"name":name,"body":old}
            return f"已读取 {len(old)} 字符，{len(old.splitlines())} 行。正文仅在本地控制台展示。"
        new = (old if tool=="append_text" else "") + text
        path = self.root / name
        # Stage in the same directory. Windows rename refuses existing targets.
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as f:
            tmp = Path(f.name)
            f.write(new.encode())
        try:
            if self.load(name) != old:
                raise ValueError("File changed")
            if old is None:
                os.link(tmp,path)
            else:
                tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
        self.preview = {"name":name,"body":new}
        return f"写入成功，共 {len(new)} 字符"
