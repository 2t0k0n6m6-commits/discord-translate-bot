"""translate.py のユニットテスト."""

import unittest

import translate as tr


class TestTranslateFormatting(unittest.TestCase):
    def test_needs_summary_threshold(self) -> None:
        self.assertFalse(tr.needs_summary("NVDA beats earnings by 10%."))
        self.assertTrue(tr.needs_summary("A" * 260))
        self.assertFalse(tr.needs_summary("台積電營收成長" * 5))
        self.assertTrue(tr.needs_summary("台積電營收成長" * 25))

    def test_build_embed_payloads_short(self) -> None:
        payloads = tr.build_embed_payloads(
            ja="$NVDA の売上が前年比 **+80%** と急増しました。",
            summary="",
            ch_name="半導体",
            reply_to_id="1234567890",
        )
        self.assertEqual(len(payloads), 1)
        p = payloads[0]
        self.assertEqual(p["message_reference"]["message_id"], "1234567890")
        embed = p["embeds"][0]
        self.assertEqual(embed["color"], tr.EMBED_COLOR)
        self.assertNotIn("📌", embed["description"])
        self.assertIn("**+80%**", embed["description"])
        self.assertEqual(embed["footer"]["text"], "🌐 自動翻訳｜半導体")

    def test_build_embed_payloads_with_summary(self) -> None:
        payloads = tr.build_embed_payloads(
            ja="・売上は **636億ドル**\n・EPSは **39.93ドル**",
            summary="$MU は売上・EPSとも予想上振れで好決算",
            ch_name="米国株",
            reply_to_id="999",
        )
        self.assertEqual(len(payloads), 1)
        desc = payloads[0]["embeds"][0]["description"]
        self.assertTrue(desc.startswith("> 📌 **要点**：$MU は売上・EPSとも予想上振れで好決算\n\n"))

    def test_build_embed_payloads_split_long(self) -> None:
        long_ja = ("これは長いテスト文章です。\n" * 400).strip()
        payloads = tr.build_embed_payloads(
            ja=long_ja,
            summary="長文の1行要約",
            ch_name="米レポート",
            reply_to_id="555",
        )
        self.assertGreaterEqual(len(payloads), 2)
        self.assertIn("message_reference", payloads[0])
        self.assertNotIn("message_reference", payloads[1])
        self.assertIn("(1/", payloads[0]["embeds"][0]["footer"]["text"])
        self.assertIn("(2/", payloads[1]["embeds"][0]["footer"]["text"])
        for p in payloads:
            self.assertLessEqual(len(p["embeds"][0]["description"]), 4096)


class TestResolveChannels(unittest.TestCase):
    def test_resolve_channels_matches_text_and_announcement(self) -> None:
        def fake_discord(method, path, body=None):
            if path == "/users/@me/guilds":
                return 200, [{"id": "g1"}]
            if path == "/guilds/g1/channels":
                return 200, [
                    {"id": "100", "name": "┣-ai", "type": 4},  # カテゴリは無視
                    {"id": "101", "name": "🤪外国人あおり", "type": 0},
                    {"id": "102", "name": "┣-AI", "type": 0},  # 大文字小文字を区別しない
                    {"id": "103", "name": "ai公式", "type": 5},  # アナウンスチャンネルも対象
                    {"id": "104", "name": "┣-ai", "type": 2},  # ボイスチャンネルは無視
                    {"id": "999", "name": "その他", "type": 0},
                ]
            return 404, {}

        base = {"111": "既存"}
        resolved = tr.resolve_channels(base, ["🤪外国人あおり", "┣-ai", "ai公式"], discord_fn=fake_discord)
        self.assertEqual(
            resolved,
            {
                "111": "既存",
                "101": "🤪外国人あおり",
                "102": "┣-ai",
                "103": "ai公式",
            },
        )

    def test_resolve_channels_keeps_base_on_duplicate_or_error(self) -> None:
        def fail_discord(method, path, body=None):
            return 500, "error"

        base = {"111": "既存"}
        resolved = tr.resolve_channels(base, ["ai"], discord_fn=fail_discord)
        self.assertEqual(resolved, {"111": "既存"})


if __name__ == "__main__":
    unittest.main()
