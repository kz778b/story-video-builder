from pathlib import Path
import json
from style_tools import compare_stats, overlap_runs, self_check, style_stats


def test_style_stats_and_overlap():
    sample = "မိုးရွာနေတယ်။ ဘာဖြစ်မလဲဆိုတာ မသိသေးဘူး။ ဒီညမှာ အိမ်ဟောင်းထဲက အသံကို ဘယ်သူကြားခဲ့တာလဲ မသိဘူး။ အဖြေက မနက်ဖြန်မှ ပေါ်လာမယ်။"
    stats = style_stats(sample)
    assert stats["sentence_count"] == 4
    assert overlap_runs(sample, [sample])
    assert compare_stats(stats, stats, 0.1) == []


def test_style_check_flags_copy_and_far_stats():
    sample = "ဒီဇာတ်လမ်းက အရမ်းထူးဆန်းတယ်။ မနက်ဖြန်မှာ ဘာဖြစ်မလဲ မသိဘူး။ အိမ်ဟောင်းထဲမှာ ဘာတွေရှိလဲ ဘယ်သူမှ မသိဘူး။"
    result = self_check(sample, [sample], style_stats(sample), 0.01)
    assert result["ok"] is False
    assert result["overlap_runs"]


def test_style_learner_stub_outputs(tmp_path, monkeypatch):
    import style_learn
    sample_dir = tmp_path / "style" / "samples"
    sample_dir.mkdir(parents=True)
    (sample_dir / "best_one.txt").write_text("မိုးရွာတယ်။ ဒီညမှာ ဘာဖြစ်မလဲ မသိသေးဘူး။", encoding="utf-8")
    monkeypatch.setattr(style_learn, "ROOT", tmp_path)
    monkeypatch.setattr(style_learn, "config", lambda: {"stub_mode": True})
    assert style_learn.main() == 0
    assert (tmp_path / "style" / "style_stats.json").exists()
    assert (tmp_path / "style" / "style_guide.md").exists()
    assert (tmp_path / "style" / "rhythm_refs.md").exists()
