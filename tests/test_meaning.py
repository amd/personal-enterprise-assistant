# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Turning cosines into a scale, and the two things that scale must not do.

Ranking on raw cosine works only while every vector is the same kind of thing.
Measured on this corpus, text and image vectors sit 0.083 apart for the same
query -- so once a deck's diagrams are indexed, "nearest cosine" answers "which
vectors are the same modality as the query" rather than "which say what the
query asks". ``meaning`` is the correction, ported from DigUp's ``Searcher``.

Two properties are load-bearing and pull in opposite directions:

``TestItLeavesTextOnlyRankingAlone`` is the safety property. The whole index is
text today, so this change must move nothing. If it does, the regression is in
the live product and not in whatever images eventually need.

``TestItClosesTheModalityGap`` is the point of doing it at all: an image that
answers the query must be able to outrank a text chunk that doesn't, despite
scoring lower in absolute cosine. That cannot happen before this, and it is why
images wait on ranking rather than the other way round.
"""

from __future__ import annotations

import numpy as np
import pytest

from chief_of_staff.search.vector import DOC_STEP, MIN_DEVIATION, meaning

TEXT = "text"
IMAGE = "image"


def labels(*counts: tuple[str, int]) -> np.ndarray:
    return np.array([name for name, n in counts for _ in range(n)])


def everything(size: int) -> np.ndarray:
    """A scale mask that excludes nothing -- the single-document case."""
    return np.ones(size, dtype=bool)


class TestItLeavesTextOnlyRankingAlone:
    def test_the_order_is_unchanged(self):
        """An affine transform of the cosines, so every pair keeps its order.

        Stated as a property over random scores rather than a worked example,
        because the claim is about *all* inputs: the day this stops holding,
        text retrieval has silently changed for every user and no example-based
        test would have been looking at the pair that moved.
        """
        rng = np.random.default_rng(0)
        scores = rng.random(500).astype(np.float32)
        modalities = labels((TEXT, 500))

        z = meaning(scores, modalities, everything(500))
        assert list(np.argsort(-z)) == list(np.argsort(-scores))

    def test_z_says_how_unusual_a_score_is_not_how_high(self):
        """The reason for the change, in one assertion.

        0.62 is a middling cosine and would lose any absolute threshold set to
        exclude junk -- but against a corpus that answers this query at 0.3 it
        is the standout. Absolute cosine cannot express that; this can.
        """
        scores = np.array([0.62] + [0.30] * 99, dtype=np.float32)
        z = meaning(scores, labels((TEXT, 100)), everything(100))
        assert z[0] > 2.0
        assert z[1] < 0.0


class TestItClosesTheModalityGap:
    def test_an_image_can_outrank_a_text_chunk_that_scores_higher(self):
        """The measured gap, reproduced: images 0.083 below text throughout.

        The best image here is the best *answer* -- it stands furthest above
        what its own modality normally scores -- yet its raw cosine is below a
        text chunk that is merely typical. Ranking on cosine returns the text
        chunk; ranking on meaning returns the image.
        """
        gap = 0.083
        text = np.full(40, 0.70)
        image = np.full(40, 0.70 - gap)
        text[0] = 0.72  # typical-plus, nothing special
        image[0] = 0.75 - gap  # the standout of its own kind
        scores = np.concatenate([text, image]).astype(np.float32)
        modalities = labels((TEXT, 40), (IMAGE, 40))

        assert scores[40] < scores[0]  # the image loses on cosine
        z = meaning(scores, modalities, everything(80))
        assert z[40] > z[0]  # and wins on meaning

    def test_a_small_modality_borrows_the_overall_average(self):
        """Fewer than 20 rows is not a distribution, it is a handful.

        Centering three images on their own mean would place them at z~0 by
        construction -- scored against themselves, so never able to stand out
        and never able to look bad. Borrowing the overall mean keeps them
        comparable until there are enough to say what "typical" means for them.
        """
        scores = np.concatenate([np.full(100, 0.5), np.full(3, 0.9)]).astype(np.float32)
        modalities = labels((TEXT, 100), (IMAGE, 3))

        z = meaning(scores, modalities, everything(103))
        # Centred on its own mean the trio would be exactly 0. It is not,
        # because 3 < MIN_MODALITY_ROWS.
        assert z[100] > 1.0
        assert z[100] == pytest.approx(z[101])


class TestLongDocumentsDoNotSetTheScale:
    def test_chunk_forty_one_onward_is_scored_but_not_counted(self):
        """A 200-chunk document must not decide what "typical" means.

        Its tail is scored and can still win -- it is only kept out of the mean
        and the deviation. Without this, one long file pulls the average toward
        its own subject for *every* query, so the gate it sets is a fact about
        the library rather than about the question.
        """
        # Sixty one-chunk documents, then one 240-chunk deck the query likes
        # all the way through. The ordinary scores are spread rather than flat,
        # so the deviation is real and the test cannot pass on the floor.
        short = np.linspace(0.40, 0.60, 60)
        deck = np.full(240, 0.9)
        scores = np.concatenate([short, deck]).astype(np.float32)
        chunk_index = np.concatenate([np.zeros(60, dtype=int), np.arange(240)])
        size = len(scores)

        counted = meaning(scores, labels((TEXT, size)), chunk_index <= DOC_STEP)
        everything_counts = meaning(scores, labels((TEXT, size)), everything(size))

        # Excluded, the 0.5 rows are ordinary; counted, the same rows look like
        # outliers, because the tail has moved the mean up beneath them.
        assert counted[0] > everything_counts[0]

    def test_a_mask_that_excludes_everything_falls_back_to_counting_it_all(self):
        """Dividing by an empty pool is a NaN, and NaN sorts unpredictably into
        the middle of the results rather than the bottom."""
        scores = np.array([0.9, 0.1], dtype=np.float32)
        z = meaning(scores, labels((TEXT, 2)), np.zeros(2, dtype=bool))
        assert not np.isnan(z).any()
        assert z[0] > z[1]


class TestAFlatDistributionDoesNotManufactureConfidence:
    def test_identical_scores_do_not_divide_by_zero(self):
        scores = np.full(50, 0.4, dtype=np.float32)
        z = meaning(scores, labels((TEXT, 50)), everything(50))
        assert not np.isnan(z).any()
        assert np.allclose(z, 0.0)

    def test_float_noise_cannot_reach_the_gate(self):
        """Without the floor this is the dangerous case, not the obvious one.

        Fifty vectors agreeing to six decimal places have a real deviation near
        1e-7, so a rounding difference divides out to a z in the thousands and
        sails through a gate set at 2.0 -- the query matched nothing, and the
        ranking reports certainty.
        """
        scores = np.full(50, 0.4, dtype=np.float32)
        scores[0] = np.float32(0.4000001)
        z = meaning(scores, labels((TEXT, 50)), everything(50))
        assert abs(z[0]) < 1.0
        assert float(np.std(scores)) < MIN_DEVIATION
