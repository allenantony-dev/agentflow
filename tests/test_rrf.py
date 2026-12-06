from agents.retriever import rrf


def test_rrf_rewards_agreement():
    # 3 is only 2nd and 3rd, but found by both searches; 1 and 4 each top a single list.
    assert rrf([[1, 3, 2], [4, 5, 3]])[0] == 3


def test_rrf_scores():
    # score = sum of 1 / (k + rank): 3 -> 1/62 + 1/63, 1 -> 1/61, 4 -> 1/61, 2 -> 1/63, 5 -> 1/62
    assert rrf([[1, 3, 2], [4, 5, 3]]) == [3, 1, 4, 5, 2]


def test_rrf_single_ranking_keeps_order():
    assert rrf([[7, 8, 9]]) == [7, 8, 9]


def test_rrf_empty():
    assert rrf([[], []]) == []
    assert rrf([[], [5, 6]]) == [5, 6]


def test_rrf_k_controls_rank_vs_agreement():
    rankings = [[1, 2, 3], [4, 5, 3]]  # 1 and 4 each top one list; 3 is third in both
    # k=60 (the standard): agreement wins. 3 -> 2/63 = 0.0317 beats 1 -> 1/61 = 0.0164.
    assert rrf(rankings, k=60)[0] == 3
    # k=0: rank dominates. 1 -> 1/1 beats 3 -> 2/3.
    assert rrf(rankings, k=0)[:2] == [1, 4]
