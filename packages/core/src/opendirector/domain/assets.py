"""Shared media input size limits for model adapters and result caching."""

MAX_ASSET_BYTES = 50 * 1024 * 1024
MAX_TEXT_BYTES = 1024 * 1024


def generation_result_bytes(protocol):
    """Largest generated result a job may save: one limit except for spliced long videos."""
    if protocol == 'h3_long_video':
        from opendirector.domain.h3_long_video import H3_LONG_VIDEO_RESULT_BYTES
        return H3_LONG_VIDEO_RESULT_BYTES
    return MAX_ASSET_BYTES
