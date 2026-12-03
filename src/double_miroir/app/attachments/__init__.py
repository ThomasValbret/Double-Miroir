from double_miroir.app.attachments.pipeline import (
    AttachmentPipeline,
    ParseResult,
    clip_head_tail,
)
from double_miroir.app.attachments.service import (
    AttachmentRecord,
    AttachmentSegment,
    AttachmentService,
)

__all__ = [
    "AttachmentPipeline",
    "AttachmentRecord",
    "AttachmentSegment",
    "AttachmentService",
    "ParseResult",
    "clip_head_tail",
]
