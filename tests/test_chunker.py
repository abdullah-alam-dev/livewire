from livewire.brain import tokens_of
from livewire.chunker import SentenceChunker


def feed_all(tokens):
    c = SentenceChunker()
    out = []
    for t in tokens:
        out += c.feed(t)
    rest = c.flush()
    return out + ([rest] if rest else [])


def test_sentences_emitted_as_soon_as_complete():
    c = SentenceChunker()
    assert c.feed("Hello there.") == []          # no trailing space yet: could be "there.com"
    assert c.feed(" How") == ["Hello there."]
    assert c.feed(" are you?") == []
    assert c.flush() == "How are you?"
    assert c.flush() is None


def test_decimals_and_abbreviations_do_not_split():
    text = "Pi is about 3.14 today. Use tools, e.g. a hammer, when needed! Dr. Who agrees."
    assert feed_all(tokens_of(text)) == [
        "Pi is about 3.14 today.", "Use tools, e.g. a hammer, when needed!", "Dr. Who agrees."]


def test_char_by_char_matches_word_tokens():
    text = 'He said "stop." Then left? Yes... really. Done'
    assert feed_all(list(text)) == feed_all(tokens_of(text))

