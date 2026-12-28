"""A chat as Telegram keeps it, and a memory that also knows what was ever opened."""
from __future__ import annotations

from dtao_live import alerts as AL
from dtao_live.alert_texts import plain


class Chat:
    def __init__(self):
        self.now_shown, self.loud, self.sent, self.html, self.edits, self.answers = {}, [], [], [], [], {}
        self.down = False                                    # nothing gets through
        self.lost = set()                                    # messages that cannot be changed any more

    def send(self, text, loud, answer_to=None):
        if self.down:
            raise RuntimeError("Telegram: HTTP 502")
        n = 100 + len(self.sent)
        self.now_shown[n], self.answers[n] = plain(text), answer_to
        self.sent.append(plain(text))
        self.html.append(text)
        self.loud.append(loud)
        return n

    def edit(self, message, text):
        if self.down:
            raise RuntimeError("Telegram: HTTP 502")
        if message in self.lost or message not in self.now_shown:
            return False
        self.now_shown[message] = plain(text)
        self.html.append(text)
        self.edits.append((message, plain(text)))
        return True


class Memory(AL.InMemory):
    def __init__(self):
        super().__init__()
        self.said = []                                       # what a problem said when it began

    def put(self, key, x):
        if key not in self.rows:
            self.said.append(f"{key}: {x.text}")
        super().put(key, x)
