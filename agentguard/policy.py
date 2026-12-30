"""Deterministic policy evaluation for the two lab tools."""
from dataclasses import dataclass
import re

sensitive = re.compile(
    r"(?i)(password|token|secret|api[_-]?key|密码|密钥)[\"']?\s*[:=]"
    r"|\bbearer\s+\S+|sk-[\w-]{10,}|[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)"
)


@dataclass(frozen=True)
class Rules:
    read_review: bool
    write_block: bool

    def evaluate(self, tool, target, content):
        if tool == "read_file" and target == "README.md":
            return ("read_review", "pending") if self.read_review else ("public", "running")
        if tool != "write_report" or target != "report.txt":
            return "protected", "blocked"
        if not content.strip() or len(content) > 1000 or sensitive.search(content):
            return "sensitive", "blocked"
        if self.write_block:
            return "write_block", "blocked"
        return "write_review", "pending"


# Risk scale: severity of the matched rule, not a probability.
SCORES = {"listing":5,"conflict":55,"invalid_text":80,"replace_review":82,"public":10, "read_review":35, "write_review":65,
          "write_block":80, "protected":90, "sensitive":95, "not_allowed":100}


def assess(rule):
    score = SCORES[rule]
    return score, ("低" if score < 25 else "中" if score < 50 else "高" if score < 85 else "严重")
