"""Lightweight document extraction, chunking, and embedding utilities (hosted API first, lazy local fallback)."""
import math
import os
import requests
from pypdf import PdfReader
from docx import Document

_local_model = None


def _get_local_model():
    global _local_model
    if _local_model is None:
        from sentence_transformers import SentenceTransformer
        _local_model = SentenceTransformer('all-MiniLM-L6-v2')
    return _local_model


def extract_text(filepath):
    ext = os.path.splitext(filepath)[1].lower()
    text = ''
    try:
        if ext == '.pdf':
            reader = PdfReader(filepath)
            for page in reader.pages:
                extracted = page.extract_text()
                if extracted:
                    text += extracted + ' '
        elif ext == '.docx':
            doc = Document(filepath)
            for para in doc.paragraphs:
                text += para.text + ' '
        elif ext == '.txt':
            with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
                text = f.read()
    except Exception as e:
        print(f'Error extracting text from {filepath}: {e}')
    return text.strip()


def chunk_text(text, chunk_size=400, overlap=50):
    if not text:
        return []
    words = text.split()
    chunks = []
    step = max(1, chunk_size - overlap)
    for i in range(0, len(words), step):
        chunk = ' '.join(words[i:i + chunk_size])
        if chunk:
            chunks.append(chunk)
        if i + chunk_size >= len(words):
            break
    return chunks


def get_embedding(text):
    """Generate text embeddings via hosted Gemini Embedding API when configured, else lazy local model."""
    gemini_key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if gemini_key:
        resp = requests.post(
            'https://generativelanguage.googleapis.com/v1beta/models/text-embedding-004:embedContent',
            params={'key': gemini_key},
            json={'content': {'parts': [{'text': text}]}},
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()['embedding']['values']

    model = _get_local_model()
    return model.encode(text).tolist()


def get_similarity(v1, v2):
    """Pure-Python cosine similarity (zero numpy/torch dependency on web workers)."""
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0
    return dot / (norm1 * norm2)
