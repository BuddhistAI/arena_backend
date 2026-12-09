"""List Scorers: anyone, signed in or not, sees every Scorer buddhist-eval registers."""


def _scorers_by_name(response):
    assert response.status_code == 200, response.text
    return {scorer["name"]: scorer for scorer in response.json()}


def test_signed_in_user_sees_every_scorer_with_its_direction(client, user_headers):
    scorers = _scorers_by_name(client.get("/scorers", headers=user_headers))

    directions = {name: scorer["direction"] for name, scorer in scorers.items()}
    assert directions == {
        "cer": "lower_is_better",
        "wer": "lower_is_better",
        "span_f1": "higher_is_better",
        "toc": "higher_is_better",
        "mcq_accuracy": "higher_is_better",
        "gemba_da": "higher_is_better",
    }


def test_each_scorer_lists_its_parameters_with_defaults(client, user_headers):
    scorers = _scorers_by_name(client.get("/scorers", headers=user_headers))

    cer = scorers["cer"]
    assert cer["label"] == "Character Error Rate (CER)"
    assert cer["parameter_schema"]["properties"]["language"]["default"] == "bo"
    iou = scorers["span_f1"]["parameter_schema"]["properties"]["iou_threshold"]
    assert (iou["default"], iou["exclusiveMinimum"], iou["maximum"]) == (0.5, 0.0, 1.0)
    assert scorers["toc"]["parameter_schema"]["properties"]["tolerance"]["default"] == 3
    assert scorers["mcq_accuracy"]["parameter_schema"]["properties"] == {}


def test_anyone_can_list_scorers_without_signing_in(client, user_headers):
    """The Docs page lists Scorers to visitors who are not signed in, and they
    see exactly what a signed-in user sees."""
    anonymous = client.get("/scorers")

    assert anonymous.status_code == 200, anonymous.text
    assert anonymous.json() == client.get("/scorers", headers=user_headers).json()


def test_each_scorer_describes_its_input_reference_and_prediction(client):
    """Each Scorer gives the JSON Schema of one Input, Reference and Prediction
    value, so the Docs page can show the shape a Predictions File must have."""
    scorers = _scorers_by_name(client.get("/scorers"))

    for name, scorer in scorers.items():
        for field in ("input_schema", "reference_schema", "prediction_schema"):
            assert isinstance(scorer[field], dict), (name, field)
    assert scorers["cer"]["prediction_schema"] == {"type": "string"}
    span = scorers["span_f1"]["prediction_schema"]
    assert span["type"] == "array"
    assert set(span["items"]["properties"]) == {"start", "end", "tag"}
    assert scorers["gemba_da"]["input_schema"]["type"] == "string"


def test_each_scorer_says_how_its_headline_metric_is_displayed(client, user_headers):
    """Each Scorer's display format: a percent or a decimal, with its decimals."""
    scorers = _scorers_by_name(client.get("/scorers", headers=user_headers))

    formats = {name: scorer["display_format"] for name, scorer in scorers.items()}
    assert formats == {
        "cer": {"style": "percent", "decimals": 2},
        "wer": {"style": "percent", "decimals": 2},
        "span_f1": {"style": "decimal", "decimals": 3},
        "toc": {"style": "decimal", "decimals": 3},
        "mcq_accuracy": {"style": "percent", "decimals": 1},
        "gemba_da": {"style": "decimal", "decimals": 1},
    }


def test_each_scorer_lists_its_public_summary_declaration(client, user_headers):
    """Each Scorer declares the aggregate numbers it lets the public see, in
    order; a Scorer may declare none."""
    scorers = _scorers_by_name(client.get("/scorers", headers=user_headers))

    assert scorers["cer"]["public_summary"] == [
        {"key": "median", "label": "Median CER", "format": {"style": "percent", "decimals": 2}},
            {
                "key": "catastrophic_rate",
                "label": "Catastrophic pages (CER > 50%)",
                "format": {"style": "percent", "decimals": 2},
            },
            {"key": "corpus", "label": "Corpus CER", "format": {"style": "percent", "decimals": 2}}
    ]
    assert [entry["key"] for entry in scorers["span_f1"]["public_summary"]] == [
        "precision",
        "recall",
        "mean_iou",
    ]
    assert scorers["toc"]["public_summary"] == []
    assert [entry["label"] for entry in scorers["mcq_accuracy"]["public_summary"]] == [
        "Correct answers",
        "Questions",
    ]
