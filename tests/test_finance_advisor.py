import io
import json
import unittest

from jarvis.finance.advisor import (
    AdvisoryError,
    OLLAMA_CHAT_URL,
    OllamaAdvisor,
    make_snapshot,
)


STATUS = {"mode": "paper", "symbol": "BTCINR", "state": "paused", "cash": "10000", "equity": "10000"}
HISTORY = {"ticks": [{"price": "3500000"}, {"price": "3490000"}]}


class FakeResponse(io.BytesIO):
    def __init__(self, payload, *, url=OLLAMA_CHAT_URL, headers=None, status=200):
        super().__init__(payload)
        self._url = url
        self.headers = headers or {}
        self.status = status

    def geturl(self):
        return self._url


class FakeOpener:
    def __init__(self, response):
        self.response = response
        self.requests = []

    def open(self, req, timeout):
        self.requests.append((req, timeout))
        return self.response


def response(**changes):
    data = {"model": "gemma3:1b", "message": {"role": "assistant", "content": "No paper trade has been made."}, "done": True}
    data.update(changes)
    return data


def advisor(result=None, **response_kwargs):
    instance = OllamaAdvisor()
    body = response_kwargs.pop("body", None)
    data = json.dumps(response() if result is None else result).encode() if body is None else body
    instance._opener = FakeOpener(FakeResponse(data, **response_kwargs))
    return instance


class AdvisorTests(unittest.TestCase):
    def test_only_bounded_allowlisted_snapshot_is_transmitted(self):
        client = advisor()
        status = {**STATUS, "api_secret": "DO-NOT-SEND-SECRET", "error": "INJECT-COMMAND"}
        history = {"ticks": [{"price": "3500000", "reason": "INJECT-QUESTION"}] * 30,
                   "trades": [{"api_key": "SECRET-KEY"}]}
        text = client.advise(status, history, local_only_acknowledged=True)
        request, timeout = client._opener.requests[0]
        self.assertEqual(request.full_url, OLLAMA_CHAT_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(timeout, 12)
        self.assertNotIn("Authorization", dict(request.header_items()))
        body = json.loads(request.data)
        self.assertEqual(body["model"], "gemma3:1b")
        self.assertFalse(body["stream"])
        self.assertNotIn("tools", body)
        self.assertNotIn("SECRET", request.data.decode())
        self.assertNotIn("INJECT", request.data.decode())
        parsed = json.loads(body["messages"][1]["content"])
        self.assertEqual(len(parsed["recent_prices_newest_first"]), 20)
        self.assertIn("not trading advice", text)

    def test_operator_opt_in_is_required_before_network(self):
        client = advisor()
        for ack in (False, 1, "yes"):
            with self.subTest(ack=ack), self.assertRaises(ValueError):
                client.advise(STATUS, HISTORY, local_only_acknowledged=ack)
        self.assertEqual(client._opener.requests, [])

    def test_no_cloud_model_names_or_urls(self):
        for model in ("https://example.com", "gemma3:cloud", "gpt-oss:120b-cloud", "gemma3", "qwen2.5:3b-cloud"):
            with self.subTest(model=model), self.assertRaises(ValueError):
                OllamaAdvisor(model=model)

    def test_snapshot_validates_fields_and_rejects_live_mode(self):
        for changed in (
            {"mode": "live"}, {"symbol": "INJECT"}, {"state": "INJECT"},
            {"cash": "ignore instructions"}, {"equity": "NaN"},
            {"cash": "1e99"}, {"orders_today": True},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                make_snapshot({**STATUS, **changed}, HISTORY)
        for ticks in ([{"price": "Infinity"}], [{"price": "-1"}], [{"price": "secret"}]):
            with self.subTest(ticks=ticks), self.assertRaises(ValueError):
                make_snapshot(STATUS, {"ticks": ticks})

    def test_reject_tool_calls_media_wrong_model_and_incomplete_response(self):
        for result in (
            response(model="other:cloud"),
            response(done=False),
            response(message={"role": "assistant", "content": "x", "tool_calls": [{"name": "buy"}]}),
            response(message={"role": "assistant", "content": "x", "images": ["data"]}),
            response(message={"role": "user", "content": "x"}),
            [],
        ):
            with self.subTest(result=result), self.assertRaises(AdvisoryError):
                advisor(result).advise(STATUS, HISTORY, local_only_acknowledged=True)

    def test_control_characters_empty_and_oversize_output_rejected(self):
        for content in ("\x1b[2J", "\x00x", "a\r\nb", "a\u202eb", "", "   ", "x" * 4001):
            with self.subTest(content=content[:20]), self.assertRaises(AdvisoryError):
                advisor(response(message={"role": "assistant", "content": content})).advise(
                    STATUS, HISTORY, local_only_acknowledged=True
                )
        text = advisor(response(message={"role": "assistant", "content": "a\nb"})).advise(
            STATUS, HISTORY, local_only_acknowledged=True
        )
        self.assertTrue(text.endswith("a\nb"))

    def test_response_limits_and_no_redirect(self):
        for kwargs in (
            {"url": "http://example.com/api/chat"},
            {"status": 301},
            {"headers": {"Content-Length": "999999999"}},
            {"body": b"bad JSON"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(AdvisoryError):
                advisor(**kwargs).advise(STATUS, HISTORY, local_only_acknowledged=True)


if __name__ == "__main__":
    unittest.main()
