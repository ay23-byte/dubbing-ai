"""A labelled order/tracking ID is an identifier, not a count."""
from dubverse_worker.tts.text import japanese_identifier_words, normalize


def test_labelled_japanese_ids_keep_every_digit_and_leave_calendar_unmodified():
    original = "注文56789は5月9日発送、金曜到着です。"
    spoken = japanese_identifier_words(original)
    assert spoken == "注文ごろくななはちきゅうは5月9日発送、金曜到着です。"
    result = normalize(original, "ja")
    assert "ごろくななはちきゅう" in result.spoken
    assert "Japanese labelled identifier digits" in result.rules
    assert japanese_identifier_words("56789円、5月9日、注文56789個") == "56789円、5月9日、注文56789個"
