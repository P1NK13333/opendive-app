# Loading this library takes seconds on a busy machine. Do it now, not inside a test that waits for something.
import anthropic  # noqa: F401
