"""The sample store: landmark numbers in SQLite, and the session boundaries
that later keep training honest."""

from __future__ import annotations

import numpy as np
import pytest

from jarvis.gesture.features import FEATURE_VERSION, feature_vector
from jarvis.gesture.store import SampleStore, new_session_id


def a_hand(seed: int = 3) -> np.ndarray:
    return np.random.default_rng(seed).normal(size=(21, 3))


def store(tmp_path) -> SampleStore:
    return SampleStore(tmp_path / "gestures.db")


def add(db: SampleStore, label: str, session: str, **kw) -> int:
    hand = a_hand()
    return db.add(
        session_id=session,
        label=label,
        hand="Right",
        raw_landmarks=hand,
        features=feature_vector(hand, "Right"),
        feature_version=FEATURE_VERSION,
        **kw,
    )


def test_a_sample_survives_the_round_trip(tmp_path):
    db = store(tmp_path)
    hand = a_hand()
    features = feature_vector(hand, "Right")
    db.add(
        session_id="s1",
        label="thumbs_up",
        hand="Right",
        raw_landmarks=hand,
        features=features,
        feature_version=FEATURE_VERSION,
    )

    [sample] = list(db.iter_samples())
    assert sample.label == "thumbs_up" and sample.hand == "Right"
    assert sample.source == "recorded"
    np.testing.assert_allclose(sample.features, features)
    # The raw points are kept too, so the feature recipe can change later
    # without re-recording anything.
    np.testing.assert_allclose(sample.raw_landmarks, hand)
    assert sample.raw_landmarks.shape == (21, 3)


def test_counts_show_whether_the_classes_are_balanced(tmp_path):
    db = store(tmp_path)
    for _ in range(5):
        add(db, "thumbs_up", "s1")
    for _ in range(2):
        add(db, "none", "s1")

    assert db.counts() == {"thumbs_up": 5, "none": 2}
    assert len(db) == 7


def test_sessions_come_back_oldest_first(tmp_path):
    """Training holds out the newest whole session, so the order matters."""
    db = store(tmp_path)
    add(db, "fist", "monday", ts=1000.0)
    add(db, "fist", "tuesday", ts=2000.0)
    add(db, "fist", "monday", ts=1500.0)

    assert db.sessions() == ["monday", "tuesday"]


def test_counts_by_session_expose_a_gesture_recorded_only_once(tmp_path):
    db = store(tmp_path)
    add(db, "fist", "s1")
    add(db, "fist", "s2")
    add(db, "wave", "s1")

    assert db.counts_by_session() == {"s1": {"fist": 1, "wave": 1}, "s2": {"fist": 1}}


def test_samples_can_be_filtered_by_feature_version(tmp_path):
    """Two feature recipes must never end up in one training run."""
    db = store(tmp_path)
    add(db, "fist", "s1")
    hand = a_hand()
    db.add(
        session_id="s1",
        label="fist",
        hand="Right",
        raw_landmarks=hand,
        features=np.zeros(4),
        feature_version=99,
        source="teach",
    )

    assert len(list(db.iter_samples())) == 2
    assert len(list(db.iter_samples(feature_version=FEATURE_VERSION))) == 1
    assert len(list(db.iter_samples(feature_version=99))) == 1


def test_samples_can_be_filtered_by_label(tmp_path):
    db = store(tmp_path)
    add(db, "fist", "s1")
    add(db, "wave", "s1")
    labels = [s.label for s in db.iter_samples(labels=["wave"])]
    assert labels == ["wave"]


@pytest.mark.parametrize("source", ["recorded", "correction", "review", "teach"])
def test_every_provenance_is_accepted(tmp_path, source):
    db = store(tmp_path)
    add(db, "fist", "s1", source=source)
    assert next(db.iter_samples()).source == source


def test_an_unknown_provenance_is_refused(tmp_path):
    """Provenance is what makes the learning loop auditable; a typo would
    quietly break it."""
    db = store(tmp_path)
    with pytest.raises(ValueError, match="source must be one of"):
        add(db, "fist", "s1", source="guessed")


def test_session_ids_are_unique(tmp_path):
    assert len({new_session_id() for _ in range(200)}) == 200


def test_the_database_is_created_with_its_parent_directory(tmp_path):
    db = SampleStore(tmp_path / "nested" / "deeper" / "gestures.db")
    assert db.path.exists()
    assert len(db) == 0


def test_reopening_keeps_the_samples(tmp_path):
    path = tmp_path / "gestures.db"
    add(SampleStore(path), "fist", "s1")
    assert len(SampleStore(path)) == 1
