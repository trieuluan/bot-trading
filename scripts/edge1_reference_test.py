import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edge1_reference as e  # noqa: E402


def test_stats_and_split():
    assert abs(e.t_p2(2.0, 10) - 0.0734) < 1e-3          # known Student-t value
    assert abs(e.t_p2(1.96, 10 ** 6) - 0.05) < 1e-3
    assert e.bh([0.001, 0.01, 0.04, 0.5, 0.9]) == {0, 1}   # 0.04 > 3/5*0.05
    weeks = {w: [0.001 * (1 if w % 2 else -1), 1] for w in range(40)}
    assert e.cluster_t(weeks)[3] == 40 and e.cluster_t({1: [1.0, 1]})[2] == 1.0  # <30 clusters -> p=1
    assert e.SPLIT1 < e.SPLIT2 and len(e.cells()) == 708 and len(set(e.cells())) == 708
    assert e.binx({'edges': [0, 1]}, 0.5) == 1 and e.binx({'edges': [0, 1]}, None) is None


if __name__ == '__main__':
    test_stats_and_split()
    print('ok')
