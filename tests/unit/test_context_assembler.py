"""Phase 16: token-budgeted context compression and verifier evidence checks."""
from app.agents.context_assembler import compress_text, fit_step_context
from app.agents.context_manager import estimate_tokens
from app.agents.verifier import _Requirement, check_evidence, quote_in_output

DOC = "\n\n".join(
    [f"Intro about the quarterly revenue report."]
    + [f"Filler paragraph number {i} about unrelated gardening topics and weather." for i in range(40)]
    + ["The refund policy deadline is 30 days according to section 4.", "Conclusion and next steps."]
)


def test_text_that_fits_is_untouched():
    assert compress_text("short text", 100, "anything") == "short text"


def test_compression_keeps_relevant_passages_and_marks_omissions():
    out = compress_text(DOC, 120, "what is the refund policy deadline")
    assert estimate_tokens(out, 4) <= 160
    assert "refund policy deadline is 30 days" in out
    assert "Intro about the quarterly revenue report." in out  # edge bias
    assert "omitted for length" in out


def test_one_giant_paragraph_is_cut_not_dropped():
    out = compress_text("word " * 5000, 100, "word")
    assert 0 < len(out) < 1000 and out.endswith("[…]") or "omitted" in out


def test_fit_compresses_memory_first_then_largest_upstream():
    memory = "<memory>\n" + "\n".join(f"- (note) fact {i} " + "x" * 80 for i in range(60)) + "\n</memory>"
    upstream = {"a": DOC, "b": "small output"}
    fitted = fit_step_context(
        budget_tokens=900, instruction="refund policy deadline", goal="goal", memory=memory, upstream=upstream
    )
    assert fitted.compressed[0] == "memory" and fitted.memory.rstrip().endswith("</memory>")
    assert fitted.upstream["b"] == "small output"  # never touched when not needed
    assert fitted.tokens <= 900 + 50


def test_fit_is_a_noop_within_budget():
    fitted = fit_step_context(budget_tokens=10_000, instruction="i", goal="g", memory="m", upstream={"a": "text"})
    assert fitted.compressed == [] and fitted.upstream == {"a": "text"}


def test_verifier_evidence_checks():
    output = "The report covers revenue growth of 12 percent in Q3."
    assert quote_in_output("revenue growth of 12 percent", output)
    assert not quote_in_output("a completely different statement here", output)
    assert not quote_in_output("short", output)
    met = _Requirement(requirement="r", met=True, evidence_type="tool", evidence="web_search")
    assert check_evidence(met, output, {"web_search"}) == (True, "")
    assert check_evidence(met, output, set())[0] is False
    none = _Requirement(requirement="r", met=True, evidence_type="none", evidence="")
    assert check_evidence(none, output, set()) == (False, "no evidence cited")
