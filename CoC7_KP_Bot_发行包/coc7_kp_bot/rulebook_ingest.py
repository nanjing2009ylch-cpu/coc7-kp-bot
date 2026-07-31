from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple


@dataclass
class RuleChunk:
    chunk_id: str
    title: str
    content: str
    tags: List[str] = field(default_factory=list)


@dataclass
class RuleKnowledgeBase:
    source_path: str
    chunks: List[RuleChunk] = field(default_factory=list)

    def search(self, keyword: str, limit: int = 5) -> List[RuleChunk]:
        key = keyword.strip().lower()
        if not key:
            return []
        scored: List[Tuple[int, RuleChunk]] = []
        for chunk in self.chunks:
            text = f"{chunk.title}\n{chunk.content}".lower()
            score = text.count(key)
            if score <= 0:
                continue
            # Tags that match keyword should rank higher.
            if any(key in tag.lower() for tag in chunk.tags):
                score += 2
            scored.append((score, chunk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [chunk for _, chunk in scored[: max(1, limit)]]

    def search_by_tag(self, tag: str, limit: int = 10) -> List[RuleChunk]:
        normalized = tag.strip().lower()
        if not normalized:
            return []
        matched = [chunk for chunk in self.chunks if any(t.lower() == normalized for t in chunk.tags)]
        return matched[: max(1, limit)]

    def tag_stats(self) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for chunk in self.chunks:
            for tag in chunk.tags:
                result[tag] = result.get(tag, 0) + 1
        return result

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def from_json(cls, raw: str) -> "RuleKnowledgeBase":
        data = json.loads(raw)
        chunks = [
            RuleChunk(
                chunk_id=str(item["chunk_id"]),
                title=str(item["title"]),
                content=str(item["content"]),
                tags=list(item.get("tags", [])),
            )
            for item in data.get("chunks", [])
        ]
        return cls(source_path=str(data.get("source_path", "")), chunks=chunks)


def ingest_rulebook_text(path: str | Path) -> RuleKnowledgeBase:
    p = Path(path)
    text = _read_rulebook_text(p)
    lines = [line.rstrip() for line in text.splitlines()]

    sections: Dict[str, List[str]] = {}
    current = "总则"
    sections[current] = []
    for line in lines:
        if _is_heading(line):
            current = line.strip()
            sections.setdefault(current, [])
            continue
        sections[current].append(line)

    chunks: List[RuleChunk] = []
    for idx, (title, content_lines) in enumerate(sections.items(), start=1):
        content = "\n".join([x for x in content_lines if x.strip()]).strip()
        if not content:
            continue
        chunk_id = f"rule_{idx:04d}"
        tags = _infer_tags(title, content)
        chunks.append(RuleChunk(chunk_id=chunk_id, title=title, content=content, tags=tags))

    return RuleKnowledgeBase(source_path=str(p), chunks=chunks)


def _read_rulebook_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf_text(path)
    return _read_text_with_fallback(path)


def _read_text_with_fallback(path: Path) -> str:
    for encoding in ["utf-8-sig", "utf-8", "gb18030", "cp936"]:
        try:
            return path.read_text(encoding=encoding)
        except Exception:
            continue
    return path.read_text(encoding="utf-8", errors="ignore")


def _extract_pdf_text(path: Path) -> str:
    candidates: List[Tuple[str, str]] = []

    # pypdf is lightweight and already in use.
    pypdf_text = _extract_pdf_text_pypdf(path)
    if pypdf_text.strip():
        candidates.append(("pypdf", pypdf_text))

    # PyMuPDF often has better CJK extraction on embedded fonts.
    pymupdf_text = _extract_pdf_text_pymupdf(path)
    if pymupdf_text.strip():
        candidates.append(("pymupdf", pymupdf_text))

    # pdfplumber is optional but can help on some files.
    pdfplumber_text = _extract_pdf_text_pdfplumber(path)
    if pdfplumber_text.strip():
        candidates.append(("pdfplumber", pdfplumber_text))

    if not candidates:
        raise RuntimeError(
            "读取 PDF 失败。请安装 pypdf / pymupdf / pdfplumber，"
            "或先将规则书转为 txt 后再导入。"
        )

    best_engine = ""
    best_text = ""
    best_score = -1.0
    for engine_name, text in candidates:
        score = _score_extracted_text(text)
        if score > best_score or (score == best_score and len(text) > len(best_text)):
            best_engine = engine_name
            best_text = text
            best_score = score

    # Keep extractor provenance for debugging quality issues.
    return f"# extractor:{best_engine}\n{best_text}"


def _extract_pdf_text_pypdf(path: Path) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception:
        return ""

    try:
        reader = PdfReader(str(path))
        pages: List[str] = []
        for idx, page in enumerate(reader.pages, start=1):
            content = page.extract_text() or ""
            pages.append(f"# Page {idx}\n{content}")
        return "\n\n".join(pages)
    except Exception:
        return ""


def _extract_pdf_text_pymupdf(path: Path) -> str:
    try:
        import fitz  # type: ignore
    except Exception:
        return ""

    try:
        pages: List[str] = []
        with fitz.open(str(path)) as doc:
            for idx, page in enumerate(doc, start=1):
                content = page.get_text("text") or ""
                pages.append(f"# Page {idx}\n{content}")
        return "\n\n".join(pages)
    except Exception:
        return ""


def _extract_pdf_text_pdfplumber(path: Path) -> str:
    try:
        import pdfplumber  # type: ignore
    except Exception:
        return ""

    try:
        pages: List[str] = []
        with pdfplumber.open(str(path)) as pdf:
            for idx, page in enumerate(pdf.pages, start=1):
                content = page.extract_text() or ""
                pages.append(f"# Page {idx}\n{content}")
        return "\n\n".join(pages)
    except Exception:
        return ""


def _score_extracted_text(text: str) -> float:
    if not text.strip():
        return -1.0

    anchors = [
        "理智",
        "检定",
        "技能",
        "调查员",
        "奖励骰",
        "惩罚骰",
        "孤注一掷",
        "疯狂",
        "战斗",
        "追逐",
        "法术",
        "对抗",
        "SAN",
        "d100",
    ]

    score = 0.0
    lowered = text.lower()
    for token in anchors:
        score += lowered.count(token.lower()) * 5.0

    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", text))
    replacement_count = text.count("\ufffd")
    score += cjk_count / 800.0
    score -= replacement_count * 0.5
    score += len(text) / 20000.0
    return score


def _is_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith("#"):
        return True
    if re.match(r"^第[一二三四五六七八九十百0-9]+[章节卷部篇].*", stripped):
        return True
    if re.match(r"^(chapter|section)\s+\d+", stripped, flags=re.IGNORECASE):
        return True
    if len(stripped) <= 30 and stripped.endswith(("：", ":")):
        return True
    return False


def _infer_tags(title: str, content: str) -> List[str]:
    text = f"{title}\n{content}"
    lowered = text.lower()
    mapping = {
        "san": ["SAN", "理智", "疯狂", "精神崩溃", "insanity"],
        "combat": ["战斗", "伤害", "护甲", "斗殴", "闪避", "攻击", "combat"],
        "skill_check": ["检定", "成功", "失败", "极难", "困难", "奖励骰", "惩罚骰", "d100", "roll"],
        "chase": ["追逐", "移动", "速度", "chase"],
        "magic": ["法术", "咒文", "仪式", "魔法", "spell"],
        "investigation": ["线索", "侦查", "聆听", "图书馆使用", "心理学", "investigation"],
        "opposed": ["对抗", "抵抗", "opposed"],
        "growth": ["成长", "改进", "提升", "improvement"],
    }
    tags: List[str] = []
    for tag, terms in mapping.items():
        if any(term.lower() in lowered for term in terms):
            tags.append(tag)
    return tags
