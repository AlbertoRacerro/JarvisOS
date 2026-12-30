import threading

from app.modules.coding.shared_reading import SharedReading


def test_a_slow_reading_is_shared_and_a_quick_one_is_done_again() -> None:
    now = [0.0]
    shared, reads = SharedReading(lambda: now[0]), []

    def read(took: float) -> int:
        now[0] += took
        reads.append(took)
        return len(reads)

    assert [shared.get("a", lambda: read(0.1)) for _ in range(2)] == [1, 2]  # nothing to gain by keeping it
    assert [shared.get("a", lambda: read(2.0)) for _ in range(3)] == [3, 3, 3]
    now[0] += 11  # five times as long as it took
    assert shared.get("a", lambda: read(2.0)) == 4
    assert shared.get("b", lambda: read(2.0)) == 5  # another folder is another reading
    shared.forget()
    assert shared.get("b", lambda: read(2.0)) == 6


def test_while_one_reads_the_others_get_the_last_known_and_never_pile_up() -> None:
    now = [0.0]
    shared, inside, go, reads = SharedReading(lambda: now[0]), threading.Event(), threading.Event(), []

    def first() -> str:
        now[0] += 1
        return "old"

    def slow() -> str:
        reads.append(1)
        inside.set()
        assert go.wait(10)
        now[0] += 1
        return "new"

    assert shared.get("a", first) == "old"
    now[0] += 10
    reader = threading.Thread(target=shared.get, args=("a", slow))
    reader.start()
    assert inside.wait(10)
    assert [shared.get("a", slow) for _ in range(5)] == ["old"] * 5 and len(reads) == 1
    go.set()
    reader.join(10)
    assert shared.get("a", slow) == "new" and len(reads) == 1


def test_a_reading_that_fails_or_grows_old_is_not_kept() -> None:
    now = [0.0]
    shared = SharedReading(lambda: now[0])

    def broken() -> None:
        now[0] += 3
        raise OSError("gone")

    for _ in range(2):
        try:
            shared.get("a", broken)
        except OSError:
            continue
        raise AssertionError("the failure was hidden")

    def changed_meanwhile() -> str:
        now[0] += 3
        shared.forget()  # the user pressed pause while this was being read
        return "before"

    assert shared.get("a", changed_meanwhile) == "before"
    assert shared.get("a", lambda: "after") == "after"
