"""Model-only relocation tests; real disk identity checks live in test_relink.py."""
from dataclasses import asdict
from unittest.mock import patch

from timelapse_maker.relink import apply_relink


def apply_verified_relocation(project, old_path, new_path):
    """Supply a reviewed candidate for synthetic references, then use real apply logic."""
    clips = [clip for clip in project.clips if clip.reference.directory == old_path]
    review = {"old_path": old_path, "new_path": new_path, "token": "model-only",
              "clips": [{"clip_id": clip.id, "reference": asdict(clip.reference),
                         "candidates": [{"directory": new_path, "status": "complete"}]}
                        for clip in clips]}
    with patch("timelapse_maker.relink.review_relink", return_value=review):
        return apply_relink(project, review, {clip.id: new_path for clip in clips})
