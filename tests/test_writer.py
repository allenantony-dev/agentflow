from agents.writer import resolve_citations

LABELS = ["app/api.py:1-50", "worker/tasks.py:51-100"]


def test_ids_become_labels():
    assert resolve_citations("Uses SET NX [S1].", LABELS) == "Uses SET NX [app/api.py:1-50]."


def test_grouped_ids_split_into_one_label_each():
    assert resolve_citations("Both [S1, S2].", LABELS) == "Both [app/api.py:1-50][worker/tasks.py:51-100]."


def test_unknown_id_is_left_for_the_eval_to_flag():
    assert resolve_citations("Made up [S9].", LABELS) == "Made up [S9]."


def test_other_brackets_untouched():
    assert resolve_citations("A list [1, 2] and [S2].", LABELS) == "A list [1, 2] and [worker/tasks.py:51-100]."
