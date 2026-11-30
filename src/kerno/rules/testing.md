# Testing: evidence before claims
- RED first: the new test fails for the right reason before any fix.
- Run tests through `kerno run -- <cmd>`; the real exit code is the evidence.
- Test behaviour and edges (empty, huge, concurrent, bad input), not internals.
- Never weaken or delete an assertion to pass.
- "Done" needs output from this turn, not from memory.
