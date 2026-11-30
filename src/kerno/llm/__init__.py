"""Optional cross-model specialists (``scout``, ``critique``, ``eye``, ``distill``). The Kerno core never imports this package.

Every specialist is single shot: one HTTP POST, one JSON answer, exit. None of them edits a file or loops.
"""
