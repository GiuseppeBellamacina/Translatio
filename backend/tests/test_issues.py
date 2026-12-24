from app.models.schemas import TranslationResult


async def test_a_failing_paragraph_keeps_the_others_and_only_it_is_retried(llm):
    from app.agents.pipeline import TranslationPipeline
    from app.services.chunker import TextBlock

    broken = True

    def handler(text, _call):
        source = text.split("to italian:")[-1].strip()
        if broken and "Two." in source:
            raise ConnectionError("network down")
        return TranslationResult(translated_text=source.upper())

    llm.handlers[TranslationResult] = handler
    pipeline = TranslationPipeline(llm=llm, enable_review=False)
    blocks = [TextBlock(tag_name="p", text=t) for t in ["One.", "Two."]]

    events = [e async for e in pipeline.translate_chapter(blocks)]
    checkpoint = next(e for e in events if e.event_type == "chunk_done")
    assert checkpoint.data["translations"] == ["ONE.", None]
    assert checkpoint.data["errors"] == {1: "network down"}

    broken, before = False, len(llm.calls_for(TranslationResult))
    events = [e async for e in pipeline.translate_chapter(blocks, previous=["ONE.", None])]
    assert events[-1].data["translated_blocks"] == ["ONE.", "TWO."]
    assert len(llm.calls_for(TranslationResult)) == before + 1


async def test_the_reason_is_kept_and_listed_until_the_paragraph_is_translated(db, sample_epub):
    from app.agents.pipeline import TranslationProgress
    from app.api.routers.books import get_issues
    from app.db.database import async_session
    from app.db.models import Book, Chapter, ChapterStatus
    from app.services.job_store import JobStore

    async with async_session() as session:
        book = Book(filename="s.epub", original_path=str(sample_epub), translated_path="x")
        session.add(book)
        await session.flush()
        chapter = Chapter(book_id=book.id, item_id="a", order_index=1)
        session.add(chapter)
        await session.commit()
        book_id, chapter_id = book.id, chapter.id

    async def save(offset, translations, errors):
        data = dict(offset=offset, translations=translations, errors=errors, total_blocks=4)
        await JobStore(book_id).handle(
            TranslationProgress(event_type="chunk_done", chapter_index=1, data=data)
        )

    async def close():  # what the run does when the unit is over
        async with async_session() as session:
            chapter = await session.get(Chapter, chapter_id)
            chapter.status = ChapterStatus.failed
            await session.commit()

    await save(0, ["ok", None, "ok", "ok"], {1: "network down"})
    await close()
    async with async_session() as session:
        found = await get_issues(book_id, session)
    assert found["downloadable"]
    assert [i["reason"] for i in found["issues"] if i["block"] == 1] == ["network down"]

    await save(1, ["ok"], {})
    await close()
    async with async_session() as session:
        assert (await get_issues(book_id, session))["issues"] == []
