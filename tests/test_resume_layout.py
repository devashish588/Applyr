"""Layout-aware resume parser: dates, titles, links, sections. Uses a generated PDF."""
import os
import tempfile

import pytest

from core.services import resume_layout as L

fitz = pytest.importorskip("fitz")


def _pdf(tmp, two_col=False):
    doc = fitz.open()
    pg = doc.new_page(width=595, height=842)

    def put(x, y, text, size=10, bold=False, italic=False):
        font = "hebo" if bold else ("heit" if italic else "helv")
        pg.insert_text((x, y), text, fontsize=size, fontname=font)
        return fitz.Rect(x, y - size, x + fitz.get_text_length(text, font, size), y + 2)

    put(220, 40, "Asha Verma", 24)
    put(140, 62, "ML Engineer | Python | RAG")
    r = put(110, 78, "asha@example.com | +91 98765 43210 | Pune, India | asha.dev")
    pg.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(r.x1 - 40, r.y0, r.x1, r.y1), "uri": "https://asha.dev/"})
    put(36, 110, "Experience", 12, bold=True)
    put(36, 128, "Machine Learning Engineer | Acme Labs (Bengaluru)", 11, bold=True)
    put(470, 128, "Jan 2024 – Present", italic=True)
    put(36, 142, "• Built a retrieval service in Python and FastAPI serving 2M queries a day.")
    put(48, 154, "Cut p95 latency by 40% with caching.")
    put(36, 172, "Data Analyst Intern | Beta Corp", 11, bold=True)
    put(470, 172, "06/2023 - 12/2023", italic=True)
    put(36, 186, "• Wrote SQL dashboards in Power BI.")
    put(36, 210, "Projects", 12, bold=True)
    r = put(36, 228, "DocSearch | FastAPI, ChromaDB, Docker", 11, bold=True)
    pg.insert_link({"kind": fitz.LINK_URI, "from": r, "uri": "https://github.com/asha/docsearch"})
    put(540, 228, "2025")
    put(36, 242, "• Hybrid search with BM25 and dense vectors.")
    put(36, 266, "Education", 12, bold=True)
    put(36, 284, "Indian Institute of Technology, Delhi", 11, bold=True)
    put(470, 284, "Aug 2019 – May 2023", italic=True)
    put(36, 298, "B.Tech in Computer Science | CGPA: 8.6/10")
    put(36, 322, "Skills", 12, bold=True)
    put(36, 338, "Languages: Python, SQL, R", bold=True)
    put(36, 352, "ML & Data: PyTorch, Hybrid Retrieval (BM25, RRF), Pandas", bold=True)
    path = os.path.join(tmp, "r.pdf")
    doc.save(path)
    doc.close()
    return path


@pytest.fixture()
def parsed():
    tmp = tempfile.mkdtemp()
    return L.parse_file(_pdf(tmp))


def test_header_contact_and_links(parsed):
    assert parsed["name"] == "Asha Verma"
    assert parsed["headline"].startswith("ML Engineer")
    assert parsed["email"] == "asha@example.com" and parsed["phone"] == "+91 98765 43210"
    assert parsed["portfolio"] == "https://asha.dev" and parsed["location"] == "Pune, India"


def test_experience_titles_companies_and_dates(parsed):
    e1, e2 = parsed["experience"]
    assert (e1["title"], e1["company"], e1["location"]) == ("Machine Learning Engineer", "Acme Labs", "Bengaluru")
    assert (e1["start_date"], e1["end_date"], e1["start_iso"]) == ("Jan 2024", "Present", "2024-01")
    assert len(e1["bullets"]) == 1 and e1["bullets"][0].endswith("Cut p95 latency by 40% with caching.")
    assert (e2["start_iso"], e2["end_iso"]) == ("2023-06", "2023-12")
    assert "Python" in e1["technologies_used"] and "R" not in e1["technologies_used"]


def test_projects_education_skills(parsed):
    p = parsed["projects"][0]
    assert p["name"] == "DocSearch" and p["tech_stack"] == ["FastAPI", "ChromaDB", "Docker"]
    assert p["github"] == "https://github.com/asha/docsearch"
    ed = parsed["education"][0]
    assert ed["institution"] == "Indian Institute of Technology, Delhi"
    assert (ed["degree"], ed["field"], ed["cgpa"]) == ("B.Tech", "Computer Science", "8.6/10")
    assert (ed["start_year"], ed["end_year"]) == ("2019", "2023")
    assert parsed["skills_categorized"]["ML & Data"][1] == "Hybrid Retrieval (BM25, RRF)"
    assert parsed["coverage"] == 100 and L.confidence(parsed) >= 95


def test_dates_and_skill_matching():
    assert L.find_dates("Intern   Sept 2021 to Current")["end_date"] == "Present"
    assert L.find_dates("2019 - 2023")["start_iso"] == "2019"
    assert L.techs_in("Built RAG with Go and React", ["R", "Go", "React"]) == ["Go", "React"]


def _projects(*lines):
    from core.services import resume_layout as rl
    text = "\n".join(["Priya Sharma", "priya@example.com", "PROJECTS", *lines, "SKILLS", "Python, React, " + "Docker, " * 12 + "Git"])
    return rl.LayoutResumeParser().parse_rows(rl.rows_from_text(text))["projects"]


def test_plain_project_names_between_bullets_start_a_new_project():
    got = _projects("DocSearch", "• Built a search engine using Python and ChromaDB", "TaskBoard", "• Built a task app with React")
    assert [(p["name"], p["bullets"]) for p in got] == [
        ("DocSearch", ["Built a search engine using Python and ChromaDB"]), ("TaskBoard", ["Built a task app with React"])]


def test_the_wrapped_end_of_a_bullet_stays_with_it():
    long = "• Built a document search engine with hybrid retrieval and reranking that is deployed on AWS using Docker and"
    got = _projects("DocSearch", long, "Kubernetes in production", "• Added evaluation")
    assert len(got) == 1 and got[0]["bullets"][0].endswith("Docker and Kubernetes in production")
