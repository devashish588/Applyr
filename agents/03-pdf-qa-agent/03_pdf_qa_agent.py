"""
PDF Q&A Agent — Applyr 2.0
Loads a PDF (JD, resume, or any doc) and answers questions about it, or
extracts structured job info from an uploaded JD PDF for the pipeline.

Text extraction: PyMuPDF (primary) / pdfplumber (fallback) — the same
multi-engine pattern used by core/services/resume_parser_service.py.
LLM: routed through core/ai/gateway.py (Groq -> OpenRouter -> Gemini cascade),
the same gateway every other agent in this repo uses. No local embeddings,
no vector index, no torch — JD PDFs are short enough to send whole.

Usage:
    # Interactive Q&A on any PDF
    python 03_pdf_qa_agent.py --pdf ./uploads/jd_pdfs/stripe_sde.pdf

    # Single question
    python 03_pdf_qa_agent.py --pdf doc.pdf --question "What skills are required?"

    # Pipeline mode: extract structured JD info (used by orchestrator)
    python 03_pdf_qa_agent.py --pdf ./uploads/jd_pdfs/stripe_sde.pdf --jd
"""

import argparse
import json
import os
from pathlib import Path
from typing import Tuple

from dotenv import load_dotenv

load_dotenv()


# ── Text extraction (PyMuPDF primary, pdfplumber fallback) ───────────────────
def extract_pdf_text(pdf_path: str) -> str:
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    try:
        import fitz
        doc = fitz.open(str(path))
        text = "\n".join(page.get_text() or "" for page in doc)
        doc.close()
        if text.strip():
            return text
    except ImportError:
        pass
    except Exception:
        pass

    try:
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
        if text.strip():
            return text
    except ImportError:
        pass
    except Exception:
        pass

    raise ValueError(f"Could not extract text from {pdf_path} (empty or scanned/image PDF)")


# ── LLM call via the shared AI gateway ────────────────────────────────────────
def _ask_llm(document_text: str, question: str) -> str:
    from core.ai.gateway import get_ai_gateway
    from core.ai.schemas import AIRequest

    gateway = get_ai_gateway()
    req = AIRequest(
        task="pdf_qa",
        prompt=(
            f"Document:\n{document_text[:12000]}\n\n"
            f"Question: {question}\n\n"
            "Answer using only the document above."
        ),
        temperature=0,
    )
    res = gateway.generate(req)
    return (getattr(res, "text", None) or "").strip()


# ── Pipeline mode: extract structured JD ─────────────────────────────────────
def extract_jd_info(pdf_path: str) -> dict:
    """
    Used by the orchestrator when a user uploads a JD PDF manually.
    Returns a structured dict matching the jobs table schema.
    """
    text = extract_pdf_text(pdf_path)

    extraction_prompt = """
Extract the following information from this job description.
Return ONLY a valid JSON object with these exact keys — no extra text:

{
  "title": "Job title",
  "company": "Company name",
  "location": "City, country or Remote",
  "type": "fulltime or internship or contract",
  "hr_email": "HR/apply email if present, else null",
  "apply_url": "Application URL if present, else null",
  "description_snippet": "2-3 sentence summary of the role",
  "required_skills": ["skill1", "skill2", "skill3"],
  "nice_to_have_skills": ["skill1", "skill2"],
  "experience_years": "e.g. 2-4 years or null",
  "salary": "salary range if mentioned, else null",
  "source": "uploaded_pdf"
}
"""
    raw = _ask_llm(text, extraction_prompt).strip()

    # Strip markdown fences if the LLM adds them
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    try:
        result = json.loads(raw)
        print(f"[pdf_qa] Extracted JD: {result.get('title')} at {result.get('company')}")
        return result
    except json.JSONDecodeError:
        print("[pdf_qa] Warning: could not parse JSON, returning raw text")
        return {
            "title": None,
            "company": None,
            "description_snippet": raw,
            "source": "uploaded_pdf",
            "raw_extraction": raw,
        }


# ── Single question / interactive modes (CLI convenience only) ───────────────
def single_question(document_text: str, question: str) -> str:
    answer = _ask_llm(document_text, question)
    print("\n" + "=" * 60)
    print("ANSWER")
    print("=" * 60)
    print(answer)
    return answer


def interactive_qa(document_text: str):
    print("\nPDF Q&A ready. Ask anything about this document.")
    print("    Type 'quit' to exit.\n")

    while True:
        question = input("You: ").strip()
        if question.lower() in ("quit", "exit", "q"):
            print("[pdf_qa] Session ended.")
            break
        if not question:
            continue
        answer = _ask_llm(document_text, question)
        print(f"\nAgent: {answer}\n")


# Kept for backward compatibility with any caller expecting an "index"-shaped
# object; pipeline code only ever calls extract_jd_info().
def build_index(pdf_path: str) -> str:
    text = extract_pdf_text(pdf_path)
    print(f"[pdf_qa] Loaded: {pdf_path} ({len(text)} chars)")
    return text


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Applyr — PDF Q&A Agent")
    parser.add_argument("--pdf",      required=True, help="Path to PDF file")
    parser.add_argument("--question", default=None,  help="Single question (skip for interactive)")
    parser.add_argument("--jd",       action="store_true",
                        help="Pipeline mode: extract structured job info from JD PDF")
    args = parser.parse_args()

    if args.jd:
        print(f"\nExtracting job info from: {args.pdf}\n")
        result = extract_jd_info(args.pdf)
        print("\n" + "=" * 60)
        print("EXTRACTED JOB INFO")
        print("=" * 60)
        print(json.dumps(result, indent=2))
        return result

    text = build_index(args.pdf)

    if args.question:
        single_question(text, args.question)
    else:
        interactive_qa(text)


if __name__ == "__main__":
    main()
