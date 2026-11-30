import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "samples"))


@pytest.fixture(scope="session")
def deck_path(tmp_path_factory):
    import make_samples
    return make_samples.build(str(tmp_path_factory.mktemp("decks") / "broken_deck.pptx"))


@pytest.fixture()
def deck(deck_path):
    from slidefix.parse import load_deck
    return load_deck(deck_path)
