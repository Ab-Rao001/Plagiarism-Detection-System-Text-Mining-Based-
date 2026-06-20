import os
import re
import sqlite3
from collections import Counter
from datetime import datetime
from urllib.parse import urlparse, parse_qs, unquote

from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

import requests
from pypdf import PdfReader
from docx import Document
import io
import zipfile

# Optional BeautifulSoup: app still works without it
try:
    from bs4 import BeautifulSoup
except Exception:
    BeautifulSoup = None

# ------------ app + db bootstrap ------------
from utils import init_db, get_db

app = Flask(__name__)
app.secret_key = "supersecretkey"

init_db()

BASE_DIR = os.path.dirname(__file__)
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_EXTENSIONS = {"txt", "pdf", "docx"}

# Limits
MAX_SEARCH_QUERIES = 4
MAX_RESULTS_PER_QUERY = 4
MAX_REFERENCE_LINKS = 10
HTTP_TIMEOUT = 10  # seconds

# ------------ helpers ------------
def allowed_file(name: str) -> bool:
    return "." in name and name.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

URL_REGEX = re.compile(r"https?://[^\s\)\]\}\">]+", re.IGNORECASE)

def extract_urls(text: str):
    return list(dict.fromkeys(URL_REGEX.findall(text)))

def strip_urls_from_text(text: str, urls):
    out = text
    for u in urls:
        out = out.replace(u, "")
    return out

def extract_text_from_file(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower()
    try:
        if ext == "txt":
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        if ext == "pdf":
            reader = PdfReader(path)
            parts = []
            for page in reader.pages:
                parts.append(page.extract_text() or "")
            return "\n".join(parts)
        if ext == "docx":
            doc = Document(path)
            return "\n".join(p.text for p in doc.paragraphs)
    except Exception:
        return ""
    return ""

# minimal stopwords (no heavy NLP)
STOP = set("""a an the and or but if then else for while of to in on at by with from this that these those is are was were be been being as it its into over under about above below across after before during between out up down not no nor so too very can may might should would could just more most less least than vs versus via""".split())

def tokenize_words(text: str):
    return re.findall(r"[A-Za-z0-9]+", text.lower())

def shingles(words, k=3):
    return {tuple(words[i:i+k]) for i in range(len(words) - k + 1)} if len(words) >= k else set()

def jaccard_similarity(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0

def mine_queries(text: str, max_q=MAX_SEARCH_QUERIES, k=5):
    """Pick n-gram queries from content to search when no references are present."""
    words = tokenize_words(text)
    words = [w for w in words if w not in STOP and len(w) > 2]
    grams = [" ".join(words[i:i+k]) for i in range(max(0, len(words)-k+1))]
    counts = Counter(grams)
    picks = []
    for g, _ in counts.most_common(max_q * 2):
        if len(g.split()) >= 3 and g not in picks:
            picks.append(g)
        if len(picks) >= max_q:
            break
    if not picks:
        freq = Counter(words)
        picks = [" ".join([w for w, _ in freq.most_common(5)])]
    return picks[:max_q]

# --- HTML utilities with/without BeautifulSoup ---
import html as _html
TAG = re.compile(r"<[^>]+>")
SCRIPT_STYLE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>", re.I | re.S)

def html_to_text(raw: str) -> str:
    if BeautifulSoup:
        soup = BeautifulSoup(raw, "html.parser")
        for t in soup(["script", "style", "noscript"]):
            t.decompose()
        return " ".join(soup.get_text(" ").split())
    clean = SCRIPT_STYLE.sub(" ", raw)
    clean = TAG.sub(" ", clean)
    return " ".join(_html.unescape(clean).split())

def parse_ddg_links(raw_html: str, limit=5):
    urls = []
    if BeautifulSoup:
        soup = BeautifulSoup(raw_html, "html.parser")
        candidates = soup.select("a.result__a, a[href*='duckduckgo.com/l/?uddg=']")
        for a in candidates:
            href = a.get("href") or ""
            if "duckduckgo.com/l/?" in href and "uddg=" in href:
                try:
                    href = unquote(parse_qs(urlparse(href).query).get("uddg", [""])[0])
                except Exception:
                    continue
            if href.startswith(("http://", "https://")):
                urls.append(href)
            if len(urls) >= limit:
                break
        return urls
    for m in re.finditer(r'href="([^"]+)"', raw_html):
        href = m.group(1)
        if "duckduckgo.com/l/?" in href and "uddg=" in href:
            try:
                href = unquote(parse_qs(urlparse(href).query).get("uddg", [""])[0])
            except Exception:
                continue
        if href.startswith(("http://", "https://")):
            urls.append(href)
        if len(urls) >= limit:
            break
    return urls

def ddg_search(query: str, limit=MAX_RESULTS_PER_QUERY, region="us-en", timeout=HTTP_TIMEOUT):
    # Try a couple of DuckDuckGo HTML endpoints to be more resilient
    endpoints = ["https://html.duckduckgo.com/html/", "https://duckduckgo.com/html/"]
    for url in endpoints:
        try:
            r = requests.get(
                url,
                params={"q": query, "kl": region},
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            r.raise_for_status()
            candidates = parse_ddg_links(r.text, limit=limit)
            if candidates:
                # return early when we have results
                return candidates
        except Exception as e:
            # continue to next endpoint if one fails
            print(f"ddg_search: endpoint {url} failed for query={query!r}: {e}")
            continue
    return []

def fetch_url_text(url: str, timeout=HTTP_TIMEOUT) -> str:
    try:
        resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code != 200:
            return ""
        return html_to_text(resp.text)
    except Exception:
        return ""

def grammar_check(text: str, lang="en-US"):
    try:
        if not text.strip():
            return []
        endpoint = os.getenv("LT_ENDPOINT", "https://api.languagetool.org/v2/check")
        r = requests.post(
            endpoint,
            data={"text": text[:20000], "language": lang},
            timeout=HTTP_TIMEOUT,
        )
        data = r.json()
        items = []
        for m in data.get("matches", [])[:50]:
            items.append({
                "message": m.get("message"),
                "offset": m.get("offset"),
                "length": m.get("length"),
                "replacements": [rv.get("value") for rv in m.get("replacements", [])[:3]],
                "rule": (m.get("rule") or {}).get("id"),
            })
        return items
    except Exception:
        return []

# ------------ routes ------------
@app.route("/")
def home():
    return render_template("home.html")

@app.route("/signup", methods=["POST"])
def signup():
    username = request.form["username"].strip()
    email = request.form["email"].strip()
    password = generate_password_hash(request.form["password"])
    try:
        conn = get_db()
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO users(username, email, password) VALUES(?,?,?)",
            (username, email, password),
        )
        conn.commit()
        cur.close()
        conn.close()
        flash("Signup successful! Please login.")
    except sqlite3.IntegrityError:
        flash("Username or Email already exists.")
    return redirect(url_for("home"))

@app.route("/login", methods=["POST"])
def login():
    username = request.form["username"].strip()
    password = request.form["password"]
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, username, password FROM users WHERE username=?", (username,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if row and check_password_hash(row[2], password):
        session["user_id"] = row[0]
        session["username"] = row[1]
        return redirect(url_for("checker"))
    flash("Invalid username or password.")
    return redirect(url_for("home"))

@app.route("/checker", methods=["GET", "POST"])
def checker():
    if "user_id" not in session:
        return redirect(url_for("home"))

    if request.method == "POST":
        # 1) validate + save
        file = request.files.get("file")
        if not file or not allowed_file(file.filename):
            return jsonify({"status": "error", "message": "Invalid or missing file"}), 400

        fname = secure_filename(file.filename)
        fpath = os.path.join(UPLOAD_DIR, fname)
        file.save(fpath)

        # 2) extract + split (content vs reference links)
        full_text = extract_text_from_file(fpath)
        reference_links = extract_urls(full_text)[:MAX_REFERENCE_LINKS]
        content_text = strip_urls_from_text(full_text, reference_links)

        # 3) grammar
        grammar_issues = grammar_check(content_text)

        # 4) similarity vs embedded links
        words_doc = tokenize_words(content_text)
        doc_sh = shingles(words_doc, k=3)
        similarities = []
        for url in reference_links:
            page_text = fetch_url_text(url)
            words_page = tokenize_words(page_text)
            page_sh = shingles(words_page, k=3)
            sim = round(jaccard_similarity(doc_sh, page_sh) * 100, 2)
            similarities.append({"url": url, "match_percent": sim})

        # 5) web comparison fallback (search if weak/no links)
        max_match = max([s["match_percent"] for s in similarities], default=0.0)
        search_queries = []
        if max_match < 5:
            search_queries = mine_queries(content_text, max_q=MAX_SEARCH_QUERIES, k=5)
            seen = {s["url"] for s in similarities}
            web_hits = []
            ddg_candidates = {}
            for q in search_queries:
                ddg_candidates[q] = []
                results = ddg_search(q, limit=MAX_RESULTS_PER_QUERY, region="us-en")
                ddg_candidates[q].extend(results)
                for u in results:
                    if u in seen:
                        # already compared
                        continue
                    # skip likely binary documents or large file types we can't parse well
                    if any(u.lower().endswith(ext) for ext in (".pdf", ".zip", ".exe", ".ppt", ".pptx", ".xls", ".xlsx", ".doc", ".docx")):
                        print(f"skipping candidate (file extension): {u}")
                        continue
                    page_text = fetch_url_text(u)
                    if not page_text:
                        print(f"skipping candidate (no text): {u}")
                        continue
                    words_page = tokenize_words(page_text)
                    page_sh = shingles(words_page, k=3)
                    sim = round(jaccard_similarity(doc_sh, page_sh) * 100, 2)
                    web_hits.append({"url": u, "match_percent": sim})
                    seen.add(u)
            # keep the best web hits
            similarities.extend(sorted(web_hits, key=lambda x: -x["match_percent"])[:10])
            plagiarism_score = round(max([s["match_percent"] for s in similarities], default=0.0), 2)
        else:
            plagiarism_score = round(max_match, 2)

        # 6) store
        conn = get_db()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO documents(user_id, name, content) VALUES(?,?,?)",
                (session["user_id"], fname, content_text[:5000]),
            )
            document_id = cur.lastrowid
            matched_sources = "; ".join([f"{s['url']}|{s['match_percent']}%" for s in similarities])
            cur.execute(
                "INSERT INTO plagiarism_results(document_id, plagiarism_score, matched_sources) VALUES(?,?,?)",
                (document_id, plagiarism_score, matched_sources),
            )
            conn.commit()
        except Exception as e:
            conn.rollback()
            cur.close()
            conn.close()
            return jsonify({"status": "error", "message": str(e)}), 500
        cur.close()
        conn.close()

        # 7) respond for UI
        resp = {
            "status": "success",
            "document_id": document_id,
            "plagiarism_score": plagiarism_score,
            "reference_links": reference_links,
            "similarities": similarities,        # includes search fallback hits
            "grammar_issues": grammar_issues,
            "search_queries": search_queries,    # visible for debugging/UX
        }
        # include debug details when available to help diagnose web comparison
        if 'ddg_candidates' in locals():
            resp['debug'] = {
                'ddg_candidates': ddg_candidates,
                'web_hits_count': len(web_hits),
            }
        return jsonify(resp)

    return render_template("plagiarism.html")

@app.route("/history")
def history():
    if "user_id" not in session:
        return redirect(url_for("home"))
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT d.id, d.name, d.uploaded_at, r.plagiarism_score, r.matched_sources
        FROM documents d
        LEFT JOIN plagiarism_results r ON r.document_id = d.id
        WHERE d.user_id = ?
        ORDER BY d.uploaded_at DESC
        """,
        (session["user_id"],),
    )
    rows = cur.fetchall()
    cur.close()
    conn.close()
    items = []
    for r in rows:
        items.append({
            "document_id": r[0],
            "name": r[1],
            "uploaded_at": r[2] or "",
            "score": r[3],
            "matched_sources": r[4] or "",
        })
    return render_template("history.html", items=items)


@app.route('/download/<int:document_id>')
def download(document_id):
    """Return a zip archive containing the original uploaded file and a small result summary."""
    if 'user_id' not in session:
        return redirect(url_for('home'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT d.id, d.user_id, d.name, d.uploaded_at, r.plagiarism_score, r.matched_sources FROM documents d LEFT JOIN plagiarism_results r ON r.document_id = d.id WHERE d.id = ?", (document_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return "Not found", 404
    if row[1] != session.get('user_id'):
        return "Forbidden", 403

    fname = row[2]
    fpath = os.path.join(UPLOAD_DIR, fname)

    mem = io.BytesIO()
    with zipfile.ZipFile(mem, 'w', zipfile.ZIP_DEFLATED) as z:
        # include original file if present
        if os.path.exists(fpath):
            try:
                z.write(fpath, arcname=fname)
            except Exception:
                # fallback: skip file if unreadable
                pass
        # include a result summary
        summary = []
        summary.append(f"Document: {fname}")
        summary.append(f"Uploaded at: {row[3]}")
        score = row[4]
        if score is None:
            summary.append("Plagiarism score: -")
        else:
            try:
                s = float(score)
                if s <= 1:
                    s = s * 100
                summary.append(f"Plagiarism score: {round(s,2)}%")
            except Exception:
                summary.append(f"Plagiarism score: {score}")
        summary.append("")
        summary.append("Matched sources:")
        if row[5]:
            for item in (row[5].split('; ')):
                summary.append(item)
        else:
            summary.append("(none)")
        z.writestr('result.txt', '\n'.join(summary))
    mem.seek(0)
    return send_file(mem, mimetype='application/zip', as_attachment=True, download_name=f"{os.path.splitext(fname)[0]}_result.zip")


@app.route('/document/<int:document_id>')
def document_view(document_id):
    if 'user_id' not in session:
        return redirect(url_for('home'))
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT d.id, d.user_id, d.name, d.uploaded_at, r.plagiarism_score, r.matched_sources FROM documents d LEFT JOIN plagiarism_results r ON r.document_id = d.id WHERE d.id = ?", (document_id,))
    row = cur.fetchone()
    cur.close()
    conn.close()
    if not row:
        return "Not found", 404
    if row[1] != session.get('user_id'):
        return "Forbidden", 403

    # parse matched_sources into list of (url, pct)
    sources = []
    if row[5]:
        for s in row[5].split('; '):
            if not s:
                continue
            parts = s.split('|')
            if len(parts) > 1:
                sources.append({'url': parts[0], 'label': parts[1]})
            else:
                sources.append({'url': s, 'label': ''})

    score = row[4]
    if score is None:
        score_display = None
    else:
        try:
            s = float(score)
            if s <= 1:
                s = s * 100
            score_display = round(s, 2)
        except Exception:
            score_display = score

    return render_template('document.html', doc={
        'id': row[0], 'name': row[2], 'uploaded_at': row[3], 'score': score_display, 'sources': sources
    })

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))

if __name__ == "__main__":
    app.run(debug=True)
