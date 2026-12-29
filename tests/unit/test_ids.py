import re

import pytest

from mandor.core.ids import IdPrefix, RandomIdGenerator, format_id


def test_generated_ids_are_short_lowercase_and_distinct() -> None:
    ids = {RandomIdGenerator().new(IdPrefix.CORRELATION) for _ in range(1000)}
    assert len(ids) == 1000
    assert all(re.fullmatch(r"cor_[a-z2-7]{12}", value) for value in ids)


def test_too_little_entropy_is_refused() -> None:
    with pytest.raises(ValueError, match="random bytes"):
        format_id(IdPrefix.CORRELATION, b"short")
