"""Tokens for expressions such as 2+3 or 7/2."""

OPERATORS = '+-/'


def tokenize(text):
    """'2+3' -> [2, '+', 3]. Raises ValueError on anything else."""
    out = []
    for ch in text.replace(' ', ''):
        if ch.isdigit():
            out.append(int(ch))
        elif ch in OPERATORS:
            out.append(ch)
        else:
            raise ValueError('unexpected character %r' % ch)
    return out
