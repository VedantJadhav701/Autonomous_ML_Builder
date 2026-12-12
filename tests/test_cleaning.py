"""Messy input: what is read, what is refused, and the rule that a result is never made up."""
import numpy as np
import pandas as pd
import pytest

from src import cleaning


@pytest.mark.parametrize("text,value", [
    ("Rs. 1,20,000", 120000), ("₹45,000", 45000), ("INR 1,234,567.50", 1234567.5), ("$1,200", 1200),
    ("1.2 lakh", 120000), ("2 Cr", None), ("2 crore", 20000000), ("12%", 12), ("(5,000)", -5000),
    ("-₹500", -500), ("Rs -500", -500), ("5,000/-", 5000), ("1e3", 1000), (".5", 0.5),
    ("12,34", None), ("1,2,3", None), ("abc", None), ("12 kg", None), ("nan", None), ("inf", None),
    ("", None), ("   ", None), ("()", None), ("Rs.", None), ("₹", None), ("+", None), ("(Rs)", None),
])
def test_numbers(text, value):
    assert cleaning.parse_number(text) == value


@pytest.mark.parametrize("text,iso", [
    ("2024-03-05", "2024-03-05"), ("2024/3/5 10:11:12", "2024-03-05"), ("05/03/2024", "2024-03-05"),
    ("25-03-24", "2024-03-25"), ("5 Mar 2024", "2024-03-05"), ("05-March-2024", "2024-03-05"),
    ("Mar 5, 2024", "2024-03-05"), ("31/02/2024", None), ("2024", None), ("hello", None),
])
def test_dates(text, iso):
    got = cleaning.parse_date(text)
    assert (got.isoformat() if got else None) == iso


def test_day_order_comes_from_the_whole_column_not_the_first_row():
    df = pd.DataFrame({"d": ["05/03/2024", "25/03/2024", "01/04/2024"]})
    out, recipe, report = cleaning.fit(df)
    assert out["d"].tolist() == ["2024-03-05", "2024-03-25", "2024-04-01"] and recipe["columns"]["d"]["day_first"]
    us, recipe, _ = cleaning.fit(pd.DataFrame({"d": ["05/03/2024", "03/25/2024"]}))
    assert us["d"].tolist() == ["2024-05-03", "2024-03-25"] and not recipe["columns"]["d"]["day_first"]
    _, _, report = cleaning.fit(pd.DataFrame({"d": ["05/03/2024", "07/04/2024"]}))
    assert any("ASSUMED" in e["change"] for e in report)


def test_blanks_spellings_and_codes():
    df = pd.DataFrame({"age": ["25", "N/A", "-", "31"], "city": ["Pune", "pune ", "PUNE", "Pune"],
                       "ok": ["Y", "yes", "n", "No"], "pin": ["00412", "41001", "00413", "41002"],
                       "collateral": ["None", "Gold", "None", "Gold"]})
    out, _, report = cleaning.fit(df)
    assert out["age"].isna().sum() == 2 and out["age"].dropna().tolist() == [25, 31]
    assert set(out["city"]) == {"Pune"} and out["ok"].tolist() == ["Yes", "Yes", "No", "No"]
    assert out["pin"].tolist() == ["00412", "41001", "00413", "41002"]
    assert set(out["collateral"]) == {"None", "Gold"}
    assert {e["column"] for e in report} >= {"age", "city", "ok"}


def test_a_few_bad_values_are_left_empty_and_reported_but_text_columns_stay_text():
    df = pd.DataFrame({"amt": ["100"] * 19 + ["pending"], "note": ["1", "2", "good", "bad", "ok"] * 4})
    out, recipe, report = cleaning.fit(df)
    assert recipe["columns"]["amt"]["kind"] == "number" and out["amt"].isna().sum() == 1
    assert recipe["columns"]["note"]["kind"] == "text" and out["note"].tolist()[2] == "good"
    assert any(e["column"] == "amt" and e["examples"] == ["pending"] for e in report)


def test_prediction_input_is_cleaned_the_same_way_and_refuses_what_it_cannot_read():
    train = pd.DataFrame({"income": ["Rs. 1,20,000", "Rs. 90,000"], "since": ["25/03/2024", "05/04/2024"],
                          "city": ["Pune", "Mumbai"]})
    _, recipe, _ = cleaning.fit(train)
    ready = cleaning.prepare(pd.DataFrame([{"income": 150000, "since": "05/03/2024", "city": " pune"}]), recipe, strict=True)
    row = ready.iloc[0]
    assert row["income"] == 150000 and row["city"] == "Pune"
    assert (row["since_year"], row["since_month"], row["since_day"]) == (2024, 3, 5) and "since" not in ready
    assert np.isnan(cleaning.prepare(pd.DataFrame([{"income": "", "since": None}]), recipe, strict=True).iloc[0]["income"])
    with pytest.raises(cleaning.CleaningError):
        cleaning.prepare(pd.DataFrame([{"income": "a lot"}]), recipe, strict=True)
    old_model_input = pd.DataFrame([{"income": "x"}])
    assert cleaning.prepare(old_model_input, None).equals(old_model_input)
