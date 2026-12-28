import os
import unittest
from unittest.mock import Mock
import requests
from dataclasses import replace
from app.core.config import Settings
from app.common.exceptions import AIError
from app.modules.ai.legacy_service import OpenRouter
from app.modules.webhook.service import extract


def settings():
    return Settings("A","G","ANT Agent","secret","postgresql://fake","fake-key",
                    "test/model",15,800,12000,10,3,100,7,30,search_enabled=False)


def event(mid="1",text="xin chào",sender="A",chat="A",type_="PRIVATE"):
    return {"event_name":"message.text.received","message":{
        "message_id":mid,"from":{"id":sender},"chat":{"id":chat,"chat_type":type_},"text":text}}


class Tests(unittest.TestCase):
    def test_request_shape(self):
        session=Mock()
        resp=session.post.return_value
        resp.status_code=200
        resp.json.return_value={"id":"gen-1","model":"test/model","choices":[{"finish_reason":"stop","message":{"content":"Xin chào"}}],
                                 "usage":{"prompt_tokens":50,"completion_tokens":4,"cost":0.0001}}
        c=OpenRouter(settings(),session)
        answer=c.chat([{"role":"user","content":"trước đó"}],"này")
        self.assertEqual(answer.text,"Xin chào")
        self.assertEqual(answer.prompt_tokens,50)
        call=session.post.call_args
        self.assertEqual(call.args[0],"https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(call.kwargs["headers"]["Authorization"],"Bearer fake-key")
        body=call.kwargs["json"]
        self.assertEqual(body["model"],"test/model")
        self.assertEqual(body["messages"][-1],{"role":"user","content":"này"})
        self.assertEqual(body["max_tokens"],800)
        self.assertNotIn("tools",body)
        self.assertEqual(body["provider"],{"data_collection":"deny","require_parameters":True})
        self.assertEqual(body["reasoning"],{"effort":"low"})
        self.assertFalse(call.kwargs["allow_redirects"])

    def test_provider_errors(self):
        for code,retry in [(401,False),(402,False),(403,False),(429,True),(503,True),(302,False)]:
            with self.subTest(code=code):
                mock=Mock()
                mock.post.return_value.status_code=code
                mock.post.return_value.headers={"Retry-After":"17"}
                with self.assertRaises(AIError) as raised:
                    OpenRouter(settings(),mock).chat([],"hi")
                self.assertEqual((raised.exception.code,raised.exception.retry,raised.exception.delay),
                                 (str(code),retry,17))

    def test_network_and_bad_response(self):
        m=Mock()
        m.post.side_effect=requests.Timeout("fake-key not in error")
        with self.assertRaises(AIError) as raised:
            OpenRouter(settings(),m).chat([],"hi")
        self.assertEqual(str(raised.exception),"network")
        m.post.side_effect=None
        m.post.return_value.status_code=200
        m.post.return_value.json.return_value={"choices":[{"message":{"content":None}}]}
        with self.assertRaises(AIError):
            OpenRouter(settings(),m).chat([],"hi")

    def test_acl(self):
        cfg=settings()
        self.assertEqual(extract(cfg,event()),("A","1","xin chào"))
        self.assertEqual(extract(cfg,event(text="@ANT Agent Giá 9tr3",chat="G",type_="GROUP")),("G","1","Giá 9tr3"))
        for x in [event(sender="B"),event(chat="X",type_="GROUP",text="@ANT Agent hi"),
                  event(chat="G",type_="GROUP",text="hi"),
                  event(chat="G",type_="GROUP",text="@ANT AgentExtra hi"),
                  {"event_name":"message.image.received"},event(mid="")]:
            self.assertIsNone(extract(cfg,x))
        d=event()
        d["message"]["from"]["is_bot"]=True
        self.assertIsNone(extract(cfg,d))

    def test_image_webhook_acl(self):
        cfg=settings()
        d=event()
        d["event_name"]="message.image.received"
        d["message"].pop("text")
        d["message"]["photo_url"]="https://res.cloudinary.com/demo/image.jpg"
        d["message"]["caption"]="K70E 12/256"
        self.assertEqual(extract(cfg,d),("A","1","[Ảnh người dùng gửi] K70E 12/256",
                                          "https://res.cloudinary.com/demo/image.jpg",None))
        d["message"]["album_id"]="album-1"
        self.assertEqual(extract(cfg,d)[-1],"album-1")
        d["message"].pop("album_id")
        d["message"]["media_group_id"]="album-2"
        self.assertEqual(extract(cfg,d)[-1],"album-2")
        d["message"]["chat"]={"id":"G","chat_type":"GROUP"}
        self.assertIsNone(extract(cfg,d))
        d["message"]["caption"]="@ANT Agent K70E"
        self.assertEqual(extract(cfg,d)[0],"G")
        d["message"]["from"]["id"]="unknown"
        self.assertIsNone(extract(cfg,d))
