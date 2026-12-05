"""Value objects shared by the queue, the runner and the API."""

from typing import Literal

from pydantic import BaseModel


class RunConfig(BaseModel):
    """The settings of one book's run (stored on the queue item and on the job)."""

    provider_id: int
    model: str | None = None
    review_model: str | None = None
    enable_review: bool = True
    # feature switches (agents/pipeline.Features), plus the end-of-book doubt review
    analysis: bool = True
    use_glossary: bool = True
    learn_glossary: bool = True
    enforce_glossary: bool = True
    use_compendium: bool = True
    learn_compendium: bool = True
    doubt_review: bool = True
    # after an edit touching many passages (or notes), ask before fixing them; off: fix
    ask_before_fixes: bool = True
    reflow_pdf: bool = False  # PDF output as continuous text (the page count may change)
    ocr_model: str = ""  # manga: vision model on the run's provider; "" = local easyocr
    # manga: rtl (Japanese layout, kept by translated editions) or ltr (western comics)
    reading_order: Literal["rtl", "ltr"] = "rtl"
    source_language: str | None = None  # None: the book's own
    target_language: str | None = None
    style_instructions: str = ""
    temperature: float = 0.0
    max_tokens: int | None = None
    restart: bool = False
