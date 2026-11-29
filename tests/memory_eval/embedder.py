"""Deterministic stand-in for the embedding provider, used only by the
memory retrieval evaluation. Tests never call the real provider.

Words that share a meaning map to one *concept* dimension, so paraphrases
are close (the property real embedding models provide and that lexical
search lacks); any other word maps to a hashed dimension of its own, and
function words add a small amount of shared noise, as they do in real
embeddings. This measures the RANKING and FILTERING logic of the memory
service, not the quality of any real embedding model.
"""
import hashlib
import math
import re

from app.domain.memory.models import EMBEDDING_DIMENSIONS

CONCEPTS: dict[str, tuple[str, ...]] = {
    "beverage": ("coffee", "espresso", "latte", "tea", "beverage", "drink", "drinks", "caffeine"),
    "language": ("python", "rust", "golang", "typescript", "language", "languages", "programming"),
    "home": ("live", "lives", "living", "reside", "resides", "based", "home", "moved", "relocated", "city"),
    "pet": ("dog", "dogs", "puppy", "canine", "cat", "cats", "kitten", "pet", "pets"),
    "diet": ("vegetarian", "vegan", "meat", "diet", "eat", "eats", "food", "allergic", "allergy", "peanuts"),
    "editor": ("vim", "neovim", "emacs", "vscode", "editor", "ide"),
    "deploy": ("deploy", "deploys", "deployment", "deployments", "kubernetes", "k8s", "cluster", "release", "ship"),
    "database": ("postgres", "postgresql", "database", "databases", "mysql", "sql", "db"),
    "meeting": ("meeting", "meetings", "standup", "sync", "call", "calls"),
    "schedule": ("morning", "mornings", "evening", "evenings", "weekday", "weekdays", "schedule", "time"),
    "style": ("concise", "brief", "short", "verbose", "detailed", "tone", "style", "answers", "responses"),
    "budget": ("budget", "cost", "costs", "spend", "spending", "usd", "dollars", "price"),
    "testing": ("test", "tests", "testing", "pytest", "coverage", "unit"),
    "travel": ("flight", "flights", "travel", "trip", "airport", "fly"),
    "team": ("team", "teammate", "colleague", "manager", "reports"),
    "music": ("music", "jazz", "piano", "guitar", "instrument", "play", "plays", "song", "songs"),
}
FUNCTION_WORDS = frozenset(
    ["the", "a", "an", "is", "are", "was", "were", "to", "of", "and", "or", "in", "on", "at", "for", "with", "that", "this", "it", "as", "by", "be", "i", "my", "me", "do", "does", "did", "what", "which", "who", "how", "should", "would", "can", "could", "about"]
)
_WORD = re.compile(r"[a-z0-9]+")
_WORD_TO_CONCEPT = {w: c for c, words in CONCEPTS.items() for w in words}
_CONCEPT_DIM = {c: i for i, c in enumerate(CONCEPTS)}


def _hashed_dim(token: str) -> int:
    digest = int(hashlib.sha256(token.encode()).hexdigest(), 16)
    return len(CONCEPTS) + 8 + digest % (EMBEDDING_DIMENSIONS - len(CONCEPTS) - 8)


def embed_text(text: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIMENSIONS
    for token in _WORD.findall(text.lower()):
        if token in FUNCTION_WORDS:
            vector[len(CONCEPTS)] += 0.15  # shared noise dimension
        elif token in _WORD_TO_CONCEPT:
            vector[_CONCEPT_DIM[_WORD_TO_CONCEPT[token]]] += 1.0
        else:
            vector[_hashed_dim(token)] += 0.6
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    if norm == 1.0 and not any(vector):
        vector[len(CONCEPTS) + 1] = 1.0
        return vector
    return [v / norm for v in vector]
