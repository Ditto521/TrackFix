from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.bilibili_fetcher import (
    _collect_audio_candidates,
    _select_audio_stream,
    bili_json_to_srt,
    load_saved_sessdata,
    parse_bili_identifier,
    sanitize_filename,
    save_sessdata,
    sign_wbi_params,
)
from core.srt_to_lrc import srt_to_lrc


class TestBilibiliFetcher(unittest.TestCase):
    def test_parse_bv_and_page(self) -> None:
        bvid, aid, page = parse_bili_identifier("https://www.bilibili.com/video/BV1xx411c7mD/?p=3&vd_source=abc")
        self.assertEqual(bvid, "BV1xx411c7mD")
        self.assertIsNone(aid)
        self.assertEqual(page, 3)

        bvid2, aid2, page2 = parse_bili_identifier("BV1AB411c7XY")
        self.assertEqual(bvid2, "BV1AB411c7XY")
        self.assertIsNone(aid2)
        self.assertEqual(page2, 1)

        bvid3, aid3, page3 = parse_bili_identifier("https://www.bilibili.com/video/av170001?p=2")
        self.assertIsNone(bvid3)
        self.assertEqual(aid3, 170001)
        self.assertEqual(page3, 2)

    def test_wbi_signature(self) -> None:
        signed = sign_wbi_params(
            {"bvid": "BV1xx411c7mD", "cid": 123456},
            "7cd084941338484aae1ad9425b84077c",
            "4932caff0ff746eab6f01bf08b70ac45",
        )
        self.assertIn("wts", signed)
        self.assertIn("w_rid", signed)
        self.assertEqual(len(signed["w_rid"]), 32)

    def test_bili_json_to_srt_and_to_lrc(self) -> None:
        sample_json = {
            "body": [
                {"from": 1.25, "to": 3.5, "content": "银河系闪烁着光"},
                {"from": 65.1, "to": 68.0, "content": "和你在一起"},
            ]
        }
        srt = bili_json_to_srt(sample_json)
        self.assertIn("00:00:01,250 --> 00:00:03,500", srt)
        self.assertIn("银河系闪烁着光", srt)
        self.assertIn("00:01:05,100 --> 00:01:08,000", srt)

        lrc = srt_to_lrc(srt, title="银河系", artist="", include_headers=True)
        self.assertIn("[ti:银河系]", lrc)
        self.assertNotIn("[ar:", lrc)
        self.assertIn("[00:01.25]银河系闪烁着光", lrc)
        self.assertIn("[01:05.10]和你在一起", lrc)

    def test_sanitize_and_cookie_config(self) -> None:
        self.assertEqual(sanitize_filename('a/b:c*d?"e<f>g|h'), "a_b_c_d_e_f_g_h")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            self.assertEqual(load_saved_sessdata(cfg), "")
            save_sessdata(cfg, "test_sessdata_123")
            self.assertEqual(load_saved_sessdata(cfg), "test_sessdata_123")

    def test_audio_quality_selection(self) -> None:
        mock_dash = {
            "flac": {"audio": {"id": 30251, "bandwidth": 1200000, "baseUrl": "https://example/hires.flac"}},
            "audio": [
                {"id": 30216, "bandwidth": 64000, "baseUrl": "https://example/64k.m4a"},
                {"id": 30232, "bandwidth": 132000, "baseUrl": "https://example/132k.m4a"},
                {"id": 30280, "bandwidth": 192000, "baseUrl": "https://example/192k.m4a"},
            ],
        }
        cands = _collect_audio_candidates(mock_dash)
        self.assertEqual(cands[0]["_id"], 30251)
        self.assertEqual(_select_audio_stream(cands, "auto")["_id"], 30251)
        self.assertEqual(_select_audio_stream(cands, "192k")["_id"], 30280)
        self.assertEqual(_select_audio_stream(cands, "132k")["_id"], 30232)
        self.assertEqual(_select_audio_stream(cands, "64k")["_id"], 30216)


if __name__ == "__main__":
    unittest.main()
