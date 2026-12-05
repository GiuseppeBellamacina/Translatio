from app.agents.pipeline import TranslationPipeline
from app.models.schemas import ReviewIssue, ReviewResult, TranslationResult
from app.services.documents import open_document
from tests.conftest import translate


async def test_translate_book_end_to_end(llm, sample_epub):
    events = await translate(sample_epub, TranslationPipeline(llm=llm))

    done = events[-1]
    assert done.event_type == "job_complete" and done.data["failed_units"] == []
    out = open_document(done.data["output_path"])
    texts = [out.text(i) for i, u in enumerate(out.units) if "chapter" in u.title]
    assert len(texts) == 3
    assert all("BAU" in t and "MIAO" in t for t in texts)


async def test_failed_chunk_is_not_stored_as_translated(llm, sample_epub, monkeypatch):
    monkeypatch.setattr("app.core.config.settings.chain_retries", 1)
    # the chunk call fails, then its first block too: the chunk cannot be translated
    llm.fail[TranslationResult] = [RuntimeError("boom")] * 2
    events = await translate(sample_epub, TranslationPipeline(llm=llm, enable_review=False))

    # what is stored, per unit: the failed chunk's blocks stay None, nothing else does
    saved = [e for e in events if e.event_type == "chapter_saved"]
    failed = [e for e in saved if e.data["failed_chunks"]]
    assert failed and all(None in e.data["translations"] for e in failed)
    assert all(None not in e.data["translations"] for e in saved if e not in failed)
    assert events[-1].data["failed_units"] == [e.chapter_index for e in failed]


async def test_rejected_review_triggers_one_retry(llm, sample_epub):
    llm.handlers[ReviewResult] = lambda text, n: ReviewResult(
        issues=[ReviewIssue(severity="major", description="bad")] if n == 1 else []
    )
    await translate(sample_epub, TranslationPipeline(llm=llm, max_retries=1))
    # First chunk is translated twice (rejected once), every other chunk once.
    assert len(llm.calls_for(TranslationResult)) == len(llm.calls_for(ReviewResult))


async def test_failed_chunk_call_falls_back_to_blocks_without_repeating_it(llm, monkeypatch):
    from app.agents.translator_agent import translate_blocks

    monkeypatch.setattr("app.core.config.settings.chain_retries", 3)
    llm.fail[TranslationResult] = [RuntimeError("length limit reached")]
    kwargs = dict(
        context="", chapter_summary="", glossary=[], source_language="en", target_language="it"
    )
    out, *_ = await translate_blocks(llm, ["One.", "Two."], following="Three.", **kwargs)
    assert out == ["BAU One. MIAO", "BAU Two. MIAO"]
    calls = llm.calls_for(TranslationResult)
    assert len(calls) == 3  # one failed chunk call (no identical retries) + two blocks
    assert "FOLLOWING TEXT (comes right after, do NOT translate this):\nTwo." in calls[1]
    assert "do NOT translate this):\nThree." in calls[2]


async def test_last_chunk_sees_the_start_of_the_next_unit(llm, sample_epub):
    await translate(sample_epub, TranslationPipeline(llm=llm, enable_review=False))
    prompts = llm.calls_for(TranslationResult)
    chapter_one = next(p for p in prompts if "The old lighthouse" in p.split("---")[1])
    following = chapter_one.split("FOLLOWING TEXT")[1].split("---")[0]
    assert "Chapter 2: The Letter" in following


def test_keep_unfinished_drops_only_an_added_closing_quote():
    from app.agents.translator_agent import keep_unfinished

    cut = "“Well, Kirito…Why do they want to kill"
    assert keep_unfinished(cut, "“Beh, Kirito… Perché vogliono uccidere”") == (
        "“Beh, Kirito… Perché vogliono uccidere"
    )
    assert keep_unfinished("“Done.”", "“Fatto.”") == "“Fatto.”"
    assert keep_unfinished(cut, "“Beh… perché uccidere") == "“Beh… perché uccidere"


async def test_minor_issues_do_not_trigger_a_retranslation(llm, sample_epub):
    llm.handlers[ReviewResult] = lambda text, n: ReviewResult(
        issues=[ReviewIssue(severity="minor", description="'sbigottite' is a bit literal")],
        corrected_text="not used",
    )
    await translate(sample_epub, TranslationPipeline(llm=llm))
    assert len(llm.calls_for(TranslationResult)) == len(llm.calls_for(ReviewResult))
    assert ReviewResult(issues=[ReviewIssue(severity="minor", description="x")]).approved
    assert not ReviewResult(glossary_violations=["Mara"]).approved


async def test_review_can_use_a_different_model(sample_epub):
    from tests.conftest import ScriptedLLM

    translator, reviewer = ScriptedLLM(), ScriptedLLM()
    await translate(sample_epub, TranslationPipeline(llm=translator, review_llm=reviewer))
    assert translator.calls_for(ReviewResult) == []
    assert len(reviewer.calls_for(ReviewResult)) == len(translator.calls_for(TranslationResult))


def test_do_not_translate_terms_are_shown_as_themselves():
    from app.agents.translator_agent import _format_glossary
    from app.models.schemas import GlossaryItem

    text = _format_glossary(
        [GlossaryItem(source_term="Kirito", target_term="Kirito", do_not_translate=True)]
    )
    assert text == "- Kirito → Kirito (keep exactly as written)"
    assert "[" not in text  # no marker the model could copy into the translation


async def test_features_can_turn_off_analysis_glossary_and_compendium(llm, sample_epub):
    from app.agents.pipeline import Features
    from app.core.fake_llm import _extract_source_text, meow_transform
    from app.models.schemas import AnalysisResult, CompendiumEntry, GlossaryItem

    llm.handlers[TranslationResult] = lambda prompt, n: TranslationResult(
        translated_text=meow_transform(_extract_source_text(prompt)),
        new_terms=[GlossaryItem(source_term="Mara", target_term="Marta")],
        compendium_updates=[CompendiumEntry(name="Mara", gender="female")],
    )
    off = Features(**{name: False for name in Features.__dataclass_fields__})
    pipeline = TranslationPipeline(llm=llm, enable_review=False, features=off)
    pipeline.set_glossary([GlossaryItem(source_term="lighthouse", target_term="faro")])
    events = await translate(sample_epub, pipeline)

    assert llm.calls_for(AnalysisResult) == []
    assert not any("faro" in p for p in llm.calls_for(TranslationResult))  # not used
    assert len(pipeline.glossary) == 1 and len(pipeline.compendium) == 0  # nothing learned
    saved = [t for e in events if e.event_type == "chapter_saved" for t in e.data["translations"]]
    assert any("lighthouse" in t for t in saved) and not any("faro" in t for t in saved)


def test_aligned_catches_a_paragraph_moved_onto_a_short_block():
    from app.agents.translator_agent import aligned

    sources = ["Page | 21", "I could feel my brain tingling as I listened to her voice. " * 3]
    assert aligned(sources, ["Pagina | 21", "Sentivo il cervello formicolare. " * 4])
    assert not aligned(sources, ["Sentivo il cervello formicolare. " * 4, "Era piacevole."])
    assert not aligned(sources, ["Pagina | 21"])


async def test_misaligned_chunk_output_falls_back_to_blocks(llm):
    from app.agents.translator_agent import translate_blocks

    header, paragraph = (
        "Page | 21",
        "I could feel my brain tingling as I listened to her voice. " * 3,
    )
    llm.handlers[TranslationResult] = lambda prompt, n: TranslationResult(
        translated_text=(
            f"{paragraph}\n\nIt was pleasant." if n == 1 else f"T: {prompt.rsplit(':', 1)[-1]}"
        )
    )
    kwargs = dict(
        context="", chapter_summary="", glossary=[], source_language="en", target_language="it"
    )
    out, *_ = await translate_blocks(llm, [header, paragraph], attempts=1, **kwargs)
    assert len(llm.calls_for(TranslationResult)) == 3  # the chunk, then each block
    assert len(out[0]) < 40  # the header keeps a header-sized translation


async def test_a_usable_reviewer_correction_replaces_the_translation(llm, sample_epub):
    def review(prompt, n):
        original = prompt.split("ORIGINAL TEXT")[1].split(":\n", 1)[1].split("\n\nTRANSLATION")[0]
        fixed = "\n\n".join(f"CORRETTO {p}" for p in original.split("\n\n"))
        issue = ReviewIssue(severity="major", description="a sentence left out")
        return ReviewResult(issues=[issue], corrected_text=fixed)

    llm.handlers[ReviewResult] = review
    events = await translate(sample_epub, TranslationPipeline(llm=llm))
    # no retranslation, no second review: the correction is taken as it is
    assert len(llm.calls_for(TranslationResult)) == len(llm.calls_for(ReviewResult))
    corrected = [e for e in events if e.event_type == "chunk_corrected"]
    assert corrected and corrected[0].data["issues"] == ["a sentence left out"]
    saved = [t for e in events if e.event_type == "chapter_saved" for t in e.data["translations"]]
    assert saved and all(t.startswith("CORRETTO ") for t in saved)


async def test_an_unusable_correction_falls_back_to_a_retranslation(llm, sample_epub):
    issue = ReviewIssue(severity="major", description="meaning changed")
    llm.handlers[ReviewResult] = lambda prompt, n: (
        ReviewResult(issues=[issue], corrected_text="one paragraph only")
        if n == 1
        else ReviewResult()
    )
    events = await translate(sample_epub, TranslationPipeline(llm=llm))
    assert [e.event_type for e in events if e.event_type.startswith("chunk_re")] == [
        "chunk_rejected",
        "chunk_reviewed",
    ] + ["chunk_reviewed"] * (len(llm.calls_for(ReviewResult)) - 2)
    assert len(llm.calls_for(TranslationResult)) == len(llm.calls_for(ReviewResult))
