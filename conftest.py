"""Root conftest.

Its mere presence makes pytest insert the project root onto ``sys.path`` (the
default ``prepend`` import mode), so ``import gauntlet`` works without an
editable install. Keeps the auditor runnable from a bare checkout in CI.
"""
