import json
from unittest.mock import Mock

import style_engine as engine
from plugins.cerry_style import Style
from plugins.cerry_style_depth import analyse


def sample(path, text, lang="en"):
    return dict(name=path, path=path, text=text, lang=lang, kind="letter")


def test_audience_selection_and_duplicate_holdout():
    academic = sample("lab.pdf", "Dear Professor, I study RNA splicing and gene expression.")
    copy = dict(academic, path="lab.tex", name="lab.tex")
    industry = sample("company.txt", "I would like to apply for the advertised role.")
    samples = [academic, copy, industry]
    labels = {"company.txt": {"purpose": "Industry application", "preferred": True}}
    eligible = engine.curated(samples, labels)
    assert len(eligible) == 2
    assert engine.pick_examples(eligible, "letter", "en", "industry RNA splicing", 1)[0]["path"] == "company.txt"
    labels["lab.tex"] = {"held_out": True}
    assert [s["path"] for s in engine.curated(samples, labels)] == ["company.txt"]
    assert not engine.pick_examples(eligible, "letter", "de", "job")


def test_comparison_and_final_check(tmp_path):
    style = Style(Mock(), {"DATA_DIR": tmp_path})
    assert engine.wording_changes("I leverage data.", "I use data.") == {("leverage", "use"): 1}
    letter = "I leverage data."
    ask = Mock(return_value={"issues": [
        {"sentence": letter, "reason": "Use a familiar word.", "suggestion": "I use data."},
        {"sentence": "Invented sentence.", "reason": "x", "suggestion": "y"}]})
    review = style.review_letter(letter, ask)
    assert "I use data." in review and "Invented" not in review
    style.cfg.update(use_in_chat="always", preferences="Use familiar words.")
    style.save_cfg()
    reloaded = Style(Mock(), {"DATA_DIR": tmp_path})
    assert "Use familiar words" in reloaded.chat_block("Explain alternative splicing")
    assert "EXAMPLES" not in reloaded.chat_block("Explain alternative splicing")
    assert "smallest requested edits" in reloaded.chat_block("Polish my paragraph")


def test_thorough_study_preserves_verified_evidence_and_endings():
    ending = "Thank you for considering my application."
    docs = [sample(f"letter{i}", "Dear colleague,\n" + ("middle " * 1200) + ending) for i in range(6)]
    def ask(_system, prompt):
        if "Combine these" in prompt:
            return json.dumps({"letter_en": "Direct opening."})
        assert ending in prompt
        return json.dumps({"letter_en": "Direct opening.", "observations": [
            {"habit": "Thanks the reader.", "quotes": [ending, "invented support"]}]})
    profile = analyse(docs, ask, "", "Thorough", engine.build_profile, engine.KEYS)
    assert len({e["file"] for o in profile["observations"] for e in o["evidence"]}) == 6
    assert all(e["quote"] == ending for o in profile["observations"] for e in o["evidence"])
