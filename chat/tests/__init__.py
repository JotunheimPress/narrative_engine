"""Chat tests. Fortuna is off for all of them (its default URL would be looked up on the network);
the tests that need it give a client of their own.

The embedder is off too, so they read the same in the venv (which has none) and in the image (which has
Muninn's BGE model): a test that needs one says so with `test_recall.Embedder`, which turns it on and
then off again."""
import os

from muninn import embeddings

os.environ["FORTUNA_URL"] = ""
embeddings.available = lambda: False
