"""
BliphuB RAG core
-----------------
All the "brains" of the app live here: turning documents into vectors,
storing/searching them in Chroma, and asking an LLM to answer using
what was retrieved.

Swapping in your real data later needs zero code changes - just use the
"Manage Documents" panel in the web UI (or drop files in docs/ and hit
Rebuild). Everything below is written so re-running ingestion is safe.
"""

import base64
import os
import shutil
import time
import requests
from dotenv import load_dotenv

from langchain_text_splitters import CharacterTextSplitter
from langchain_chroma import Chroma
from langchain_core.embeddings import Embeddings
from langchain_core.documents import Document

load_dotenv()

DOCS_PATH = os.path.join(os.path.dirname(__file__), "docs")
PERSIST_DIRECTORY = os.path.join(os.path.dirname(__file__), "db", "chroma_db")
COLLECTION_NAME = "bliphub"

OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
EMBED_MODEL = os.getenv("EMBED_MODEL", "nomic-embed-text")
LLM_MODEL = os.getenv("LLM_MODEL", "llama3.2")
# Max cosine distance for a knowledge-base chunk to count as relevant (lower = stricter).
RAG_MAX_DISTANCE = float(os.getenv("RAG_MAX_DISTANCE", "0.6"))


TEXT_EXT = (".txt", ".md")
DOC_EXT = (".pdf", ".docx")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")
VID_EXT = (".mp4", ".mov", ".webm", ".m4v", ".mp3", ".wav")
KB_EXT = TEXT_EXT + DOC_EXT + IMG_EXT + VID_EXT
VISION_MODEL = os.getenv("VISION_MODEL", "").strip()
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "base")


class SimpleOllamaEmbeddings(Embeddings):
    """Talks to a locally running Ollama server to turn text into vectors."""

    def __init__(self, model=EMBED_MODEL, base_url=OLLAMA_BASE_URL):
        self.model = model
        self.base_url = base_url

    def embed_documents(self, texts):
        return [self._embed(t) for t in texts]

    def embed_query(self, text):
        return self._embed(text)

    def _embed(self, text):
        timeout = int(os.getenv("EMBED_TIMEOUT", "300"))
        last = None
        for attempt in range(3):  # slow model loads can fail once, then succeed
            try:
                response = requests.post(
                    f"{self.base_url}/api/embed",
                    json={"model": self.model, "input": text},
                    timeout=timeout,
                )
                response.raise_for_status()
                return response.json()["embeddings"][0]
            except requests.exceptions.ConnectionError as e:
                raise RuntimeError(
                    "Could not reach Ollama. Make sure it is installed and running "
                    f"(ollama serve) and that '{self.model}' has been pulled "
                    f"(ollama pull {self.model})."
                ) from e
            except (requests.exceptions.Timeout, requests.exceptions.HTTPError) as e:
                last = e
                time.sleep(3)
        raise RuntimeError(f"Ollama kept failing on embeddings ({last}). Run 'ollama ps' and close other models.")


_embedding_model = SimpleOllamaEmbeddings()


def get_vector_store():
    """Open (or create) the persistent Chroma collection."""
    return Chroma(
        collection_name=COLLECTION_NAME,
        persist_directory=PERSIST_DIRECTORY,
        embedding_function=_embedding_model,
        collection_metadata={"hnsw:space": "cosine"},
    )


def list_documents():
    """List files currently sitting in docs/, newest first."""
    if not os.path.isdir(DOCS_PATH):
        return []
    files = []
    for name in os.listdir(DOCS_PATH):
        path = os.path.join(DOCS_PATH, name)
        if os.path.isfile(path) and name.lower().endswith(KB_EXT):
            files.append(
                {
                    "name": name,
                    "size_kb": round(os.path.getsize(path) / 1024, 1),
                }
            )
    return sorted(files, key=lambda f: f["name"].lower())


def save_uploaded_file(filename, file_storage):
    """Save an uploaded .txt/.md file into docs/."""
    if not filename.lower().endswith(KB_EXT):
        raise ValueError("Only .txt and .md files are supported right now.")
    os.makedirs(DOCS_PATH, exist_ok=True)
    safe_name = os.path.basename(filename)
    dest = os.path.join(DOCS_PATH, safe_name)
    file_storage.save(dest)
    return safe_name


def delete_document(filename):
    safe_name = os.path.basename(filename)
    path = os.path.join(DOCS_PATH, safe_name)
    if os.path.isfile(path):
        os.remove(path)
        return True
    return False


def _read_file(path):
    """Turn any supported file into plain text the index can embed."""
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXT_EXT:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return fh.read()
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages)
    if ext == ".docx":
        import docx
        d = docx.Document(path)
        rows = [" | ".join(c.text for c in row.cells) for t in d.tables for row in t.rows]
        return "\n".join([p.text for p in d.paragraphs] + rows)
    if ext in IMG_EXT:  # the vision model describes it and copies any visible text
        if not VISION_MODEL:
            raise RuntimeError("Set VISION_MODEL in .env (e.g. llama3.2-vision) to index images.")
        with open(path, "rb") as fh:
            img = base64.b64encode(fh.read()).decode("ascii")
        return _ollama_chat([{"role": "user", "images": [img], "content":
            "Describe this image in detail and copy any text visible in it."}], model=VISION_MODEL)
    if ext in VID_EXT:  # speech-to-text, runs locally
        from faster_whisper import WhisperModel
        segs, _ = WhisperModel(WHISPER_MODEL, compute_type="int8").transcribe(path)
        return " ".join(s.text.strip() for s in segs)
    return ""


def _load_and_split(chunk_size=1000, chunk_overlap=100):
    documents, skipped = [], []
    for name in sorted(os.listdir(DOCS_PATH)) if os.path.isdir(DOCS_PATH) else []:
        path = os.path.join(DOCS_PATH, name)
        if not (os.path.isfile(path) and name.lower().endswith(KB_EXT)):
            continue
        try:
            text = _read_file(path).strip()
        except Exception as e:
            skipped.append(f"{name}: {e}")
            continue
        if text:
            documents.append(Document(page_content=text, metadata={"source": path}))
        else:
            skipped.append(f"{name}: no readable text")

    if not documents:
        raise FileNotFoundError(f"No readable documents found in {DOCS_PATH}. {'; '.join(skipped)}")

    splitter = CharacterTextSplitter(chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    _load_and_split.skipped = skipped
    return splitter.split_documents(documents)


def rebuild_index():
    """
    Wipes the existing vector store and rebuilds it from everything
    currently in docs/. Use this after adding, editing or removing
    files so the index matches what's on disk.
    """
    chunks = _load_and_split()

    # Wipe any existing collection so old/removed docs don't linger.
    if os.path.isdir(PERSIST_DIRECTORY):
        try:
            get_vector_store().delete_collection()
        except Exception:
            pass
        shutil.rmtree(PERSIST_DIRECTORY, ignore_errors=True)

    vectorstore = Chroma.from_documents(
        documents=chunks,
        embedding=_embedding_model,
        collection_name=COLLECTION_NAME,
        persist_directory=PERSIST_DIRECTORY,
        collection_metadata={"hnsw:space": "cosine"},
    )
    return {"chunks_indexed": len(chunks), "documents": list_documents(),
            "skipped": getattr(_load_and_split, "skipped", [])}


def wipe_all_data():
    """Delete every document and clear the vector store. Fresh start."""
    if os.path.isdir(DOCS_PATH):
        for name in os.listdir(DOCS_PATH):
            path = os.path.join(DOCS_PATH, name)
            if os.path.isfile(path):
                os.remove(path)
    if os.path.isdir(PERSIST_DIRECTORY):
        shutil.rmtree(PERSIST_DIRECTORY, ignore_errors=True)


SYSTEM_PROMPT = (
    "You are the assistant inside BliphuB, a private knowledge-base chatbot. "
    "Answer the user's question using ONLY the context provided below. "
    "If the answer isn't in the context, say you don't have that information "
    "in the current knowledge base instead of guessing. Be concise and direct. "
    "When useful, mention which source document the information came from."
)


def _ollama_chat(messages, model=None, base_url=OLLAMA_BASE_URL, fmt=None,
                 temperature=0.3, timeout=180):
    """
    Ask a locally running Ollama chat model for a completion.
    `messages` may include an "images" list (base64) on a user message when a
    vision model is used. `fmt="json"` forces valid JSON output.
    """
    model = model or LLM_MODEL
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": {"temperature": temperature},
    }
    if fmt:
        payload["format"] = fmt
    try:
        response = requests.post(f"{base_url}/api/chat", json=payload, timeout=timeout)
        response.raise_for_status()
    except requests.exceptions.ConnectionError as e:
        raise RuntimeError(
            "The assistant is offline: could not reach Ollama. Make sure it is "
            "installed and running (ollama serve)."
        ) from e
    except requests.exceptions.Timeout as e:
        raise RuntimeError(
            "The assistant took too long to respond. Please try again."
        ) from e
    except requests.exceptions.HTTPError as e:
        detail = ""
        try:
            detail = response.json().get("error", "")
        except Exception:
            detail = (response.text or "")[:200]
        raise RuntimeError(
            f"Ollama returned an error for model '{model}' (HTTP {response.status_code}): "
            f"{detail or 'no details'}. If it says the model is missing, run: ollama pull {model}"
        ) from e

    return response.json()["message"]["content"]


def chat(messages, model=None, fmt=None, temperature=0.3):
    """Public wrapper used by assistant.py."""
    return _ollama_chat(messages, model=model, fmt=fmt, temperature=temperature)


def retrieve(question, k=3, max_distance=None):
    """
    Return the knowledge-base chunks that are genuinely relevant to the
    question: [{"source": ..., "text": ..., "distance": ...}, ...].
    Returns [] when the index is empty or nothing is close enough.
    """
    max_distance = RAG_MAX_DISTANCE if max_distance is None else max_distance
    if not os.path.isdir(PERSIST_DIRECTORY):
        return []
    db = get_vector_store()
    results = db.similarity_search_with_score(question, k=k)
    out = []
    for doc, distance in results:
        if distance <= max_distance:
            out.append({
                "source": os.path.basename(doc.metadata.get("source", "unknown")),
                "text": doc.page_content,
                "distance": float(distance),
            })
    return out


def answer_question(question, k=5):
    """Retrieve relevant chunks and ask a local LLM to answer using them."""
    db = get_vector_store()
    retriever = db.as_retriever(search_kwargs={"k": k})
    relevant_docs = retriever.invoke(question)

    if not relevant_docs:
        return {
            "answer": "I couldn't find anything relevant in the knowledge base yet.",
            "sources": [],
        }

    context_blocks = []
    sources = []
    for doc in relevant_docs:
        source_name = os.path.basename(doc.metadata.get("source", "unknown"))
        context_blocks.append(f"[Source: {source_name}]\n{doc.page_content}")
        if source_name not in sources:
            sources.append(source_name)

    context = "\n\n---\n\n".join(context_blocks)

    answer = _ollama_chat(
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Context:\n{context}\n\nQuestion: {question}",
            },
        ]
    )

    return {"answer": answer, "sources": sources}
