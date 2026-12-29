from __future__ import annotations

import math
import struct
import tempfile
import unittest
from pathlib import Path

import av
from mutagen.id3 import ID3
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from PIL import Image

from core.audio_processor import probe_audio, process_audio_task
from core.models import AudioMetadata, ProcessOptions
from core.srt_to_lrc import convert_srt_file_to_lrc, count_lrc_lines, srt_to_lrc


def _make_fragmented_dash_m4a(path: Path, duration_sec: float = 2.0) -> None:
    """用内置 PyAV 生成一个模拟 B 站 DASH 分片结构的 fMP4 (.m4a) 文件。"""
    sample_rate = 44100
    total_samples = int(sample_rate * duration_sec)
    frame_size = 1024

    with av.open(
        str(path),
        mode="w",
        format="mp4",
        options={"movflags": "frag_keyframe+empty_moov+default_base_moof"},
    ) as container:
        container.metadata["description"] = "Packed by Bilibili XCoder v2.0.2"
        stream = container.add_stream("aac", rate=sample_rate)
        stream.codec_context.layout = "stereo"
        stream.codec_context.bit_rate = 128000

        written = 0
        while written < total_samples:
            n = min(frame_size, total_samples - written)
            frame = av.AudioFrame(format="fltp", layout="stereo", samples=n)
            frame.sample_rate = sample_rate
            frame.pts = written
            buf = bytearray()
            for i in range(n):
                val = 0.25 * math.sin(2.0 * math.pi * 440.0 * (written + i) / sample_rate)
                buf.extend(struct.pack("<f", val))
            frame.planes[0].update(buf)
            frame.planes[1].update(buf)
            for pkt in stream.encode(frame):
                container.mux(pkt)
            written += n

        for pkt in stream.encode(None):
            container.mux(pkt)


def _make_wav(path: Path, duration_sec: float = 1.5) -> None:
    sample_rate = 44100
    total_samples = int(sample_rate * duration_sec)
    with av.open(str(path), mode="w", format="wav") as container:
        stream = container.add_stream("pcm_s16le", rate=sample_rate)
        stream.codec_context.layout = "stereo"
        frame = av.AudioFrame(format="s16", layout="stereo", samples=total_samples)
        frame.sample_rate = sample_rate
        buf = bytearray()
        for i in range(total_samples):
            val = int(8000 * math.sin(2.0 * math.pi * 523.25 * i / sample_rate))
            buf.extend(struct.pack("<hh", val, val))
        frame.planes[0].update(buf)
        for pkt in stream.encode(frame):
            container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)


class TestM4AFixer(unittest.TestCase):
    def test_srt_to_lrc_basic_and_cleaning(self) -> None:
        srt = (
            "1\n"
            "00:00:01,250 --> 00:00:04,000\n"
            "<i>第一行歌词</i>\n"
            "{\\an8}第二行补充\n\n"
            "2\n"
            "01:02:03.500 --> 01:02:06.000\n"
            "超过一小时的歌词\n"
        )
        lrc = srt_to_lrc(srt, title="银河系", artist="露早", album="单曲", offset_ms=100)
        self.assertIn("[ti:银河系]", lrc)
        self.assertIn("[ar:露早]", lrc)
        self.assertIn("[al:单曲]", lrc)
        self.assertIn("[00:01.35]第一行歌词 第二行补充", lrc)
        self.assertIn("[62:03.60]超过一小时的歌词", lrc)
        self.assertEqual(count_lrc_lines(lrc), 2)

    def test_srt_gbk_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / "gbk.srt"
            srt_content = "1\n00:00:05,000 --> 00:00:08,000\n中文GBK字幕测试\n"
            srt_path.write_bytes(srt_content.encode("gbk"))
            lrc = convert_srt_file_to_lrc(srt_path, include_headers=False)
            self.assertEqual(lrc.strip(), "[00:05.00]中文GBK字幕测试")

    def test_fix_dash_m4a_with_srt_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dash_m4a = tmp_dir / "galaxy_dash.m4a"
            srt_path = tmp_dir / "galaxy_dash.srt"
            cover_path = tmp_dir / "cover.png"
            out_m4a = tmp_dir / "galaxy_fixed.m4a"

            _make_fragmented_dash_m4a(dash_m4a, duration_sec=2.0)
            srt_path.write_text(
                "1\n00:00:00,500 --> 00:00:01,500\n银河系测试歌词\n",
                encoding="utf-8",
            )
            Image.new("RGB", (64, 64), color=(40, 120, 220)).save(cover_path)

            info = probe_audio(str(dash_m4a))
            self.assertEqual(info.codec_name, "aac")
            self.assertTrue(info.is_lossless_m4a_compatible)

            opts = ProcessOptions(
                input_audio=str(dash_m4a),
                output_m4a=str(out_m4a),
                srt_path=str(srt_path),
                embed_lyrics=True,
                export_lrc_file=True,
                metadata=AudioMetadata(
                    title="银河系",
                    artist="露早",
                    album="单曲",
                    album_artist="露早",
                    date="2026",
                    genre="Pop",
                    track_number="1",
                    track_total="5",
                    comment="已修复",
                    cover_path=str(cover_path),
                ),
            )
            res = process_audio_task(opts)
            self.assertEqual(res.mode, "无损重封装")
            self.assertGreater(res.duration_sec, 1.5)
            self.assertEqual(res.lyrics_lines, 1)
            self.assertTrue(out_m4a.is_file())
            self.assertTrue(out_m4a.with_suffix(".lrc").is_file())

            # 验证修复后的 M4A 可被 Mutagen 正常读取并再次修改保存
            mp4 = MP4(str(out_m4a))
            self.assertEqual(mp4.tags["\xa9nam"], ["银河系"])
            self.assertEqual(mp4.tags["\xa9ART"], ["露早"])
            self.assertEqual(mp4.tags["\xa9alb"], ["单曲"])
            self.assertEqual(mp4.tags["aART"], ["露早"])
            self.assertEqual(mp4.tags["\xa9day"], ["2026"])
            self.assertEqual(mp4.tags["trkn"], [(1, 5)])
            self.assertIn("[00:00.50]银河系测试歌词", mp4.tags["\xa9lyr"][0])
            self.assertIn("covr", mp4.tags)

            # 模拟 foobar2000 后续再次修改艺术家标签
            mp4.tags["\xa9ART"] = ["露早_二次修改"]
            mp4.save()
            mp4_reloaded = MP4(str(out_m4a))
            self.assertEqual(mp4_reloaded.tags["\xa9ART"], ["露早_二次修改"])

    def test_transcode_non_m4a_wav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav_path = tmp_dir / "sample.wav"
            out_m4a = tmp_dir / "sample_out.m4a"
            _make_wav(wav_path, duration_sec=1.2)

            opts = ProcessOptions(
                input_audio=str(wav_path),
                output_m4a=str(out_m4a),
                metadata=AudioMetadata(title="WAV转M4A", artist="测试歌手"),
            )
            res = process_audio_task(opts)
            self.assertIn("转码为 AAC", res.mode)
            self.assertGreater(res.duration_sec, 1.0)
            mp4 = MP4(str(out_m4a))
            self.assertEqual(mp4.tags["\xa9ART"], ["测试歌手"])

    def test_output_mp3_id3v23_for_netease_android(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            dash_m4a = tmp_dir / "dash.m4a"
            srt_path = tmp_dir / "dash.srt"
            cover_path = tmp_dir / "cover.png"
            out_mp3 = tmp_dir / "song.mp3"

            _make_fragmented_dash_m4a(dash_m4a, duration_sec=1.5)
            srt_path.write_text("1\n00:00:01,000 --> 00:00:02,000\n网易云歌词测试\n", encoding="utf-8")
            Image.new("RGB", (1200, 900), color=(250, 114, 153)).save(cover_path)

            opts = ProcessOptions(
                input_audio=str(dash_m4a),
                output_m4a=str(out_mp3),
                output_format="mp3",
                srt_path=str(srt_path),
                aac_bitrate=320000,
                metadata=AudioMetadata(
                    title="和你在一起",
                    artist="EOE",
                    album="EOEgogo",
                    date="2023",
                    cover_path=str(cover_path),
                ),
            )
            res = process_audio_task(opts)
            self.assertIn("MP3", res.mode)
            self.assertTrue(out_mp3.is_file())
            self.assertTrue(out_mp3.with_suffix(".lrc").is_file())

            mp3 = MP3(str(out_mp3))
            self.assertGreater(mp3.info.length, 1.0)
            tags = ID3(str(out_mp3))
            self.assertEqual(tags.version, (2, 3, 0))
            self.assertEqual(str(tags["TIT2"]), "和你在一起")
            self.assertEqual(str(tags["TPE1"]), "EOE")
            self.assertEqual(str(tags["TALB"]), "EOEgogo")
            apic_frames = [v for k, v in tags.items() if k.startswith("APIC:")]
            self.assertEqual(len(apic_frames), 1)
            self.assertEqual(int(apic_frames[0].encoding), 0)
            self.assertEqual(apic_frames[0].desc, "")
            self.assertEqual(apic_frames[0].data[:3], b"\xff\xd8\xff")
            self.assertTrue(any(k.startswith("USLT:") for k in tags.keys()))


if __name__ == "__main__":
    unittest.main()
