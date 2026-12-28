"""Independent mock tests; /usr/bin/python3 needs requests and Pillow only."""
import copy
import json
import unittest
from unittest.mock import Mock,patch
from dataclasses import replace
from app.core.config import Settings
from app.common.exceptions import AIError
from app.modules.ai.legacy_service import OpenRouter, sources_from
from app.modules.catalog.service import validate
from app.common.exceptions import MediaError
from app.integrations.media import image_host, download_image

def cfg():
    return Settings("A","G","ANT","secret","postgresql://test","fake",
                    "google/gemini-3.5-flash-lite",15,1800,12000,10,2,100,7,30,
                    catalog_mode="mock",image_hosts=("res.cloudinary.com",))

def response(message,finish="stop",usage=None):
    r=Mock()
    r.status_code=200
    r.json.return_value={"id":"gen-test","model":"test/model","choices":[
        {"finish_reason":finish,"message":message}],
        "usage":usage or {"prompt_tokens":100,"completion_tokens":10,"cost":.001}}
    return r

def tool(name,args):
    return {"role":"assistant","content":None,"reasoning_details":[{"type":"reasoning.encrypted","data":"opaque"}],
            "tool_calls":[{"type":"function","id":"call-test","function":{"name":name,"arguments":json.dumps(args)}}]}

def create(settings,responses):
    session=Mock()
    recorded=[]
    it=iter(responses)
    def post(*a,**kw):
        recorded.append(copy.deepcopy(kw["json"]))
        return next(it)
    session.post.side_effect=post
    return OpenRouter(settings,session),recorded

class EngineTests(unittest.TestCase):
    def test_plain_chat(self):
        client,calls=create(cfg(),[response({"content":"Chào anh"})])
        self.assertEqual(client.chat([],"Chào").text,"Chào anh")
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0]["model"],"google/gemini-3.5-flash-lite")
        self.assertEqual(calls[0]["reasoning"]["effort"],"low")
        self.assertNotIn("openrouter:web_search",json.dumps(calls[0]["tools"]))

    def test_tool_roundtrip_signature_budget_cost(self):
        first=tool("preview_price_update",{"model":"Redmi K90","ram_gb":12,
                                           "storage_gb":256,"new_price_vnd":8790000})
        client,calls=create(cfg(),[response(first,"tool_calls"),response({"content":"Giả lập giá mới 8.790.000đ"})])
        reserve,observe=Mock(return_value=True),Mock()
        ans=client.chat([],"K90 12/256 còn 8tr790k",reserve=reserve,observe=observe)
        reserve.assert_called_once()
        self.assertEqual(observe.call_count,2)
        self.assertAlmostEqual(ans.cost,.002)
        a,t=calls[1]["messages"][-2:]
        self.assertEqual(a["reasoning_details"],first["reasoning_details"])
        self.assertEqual(t["tool_call_id"],first["tool_calls"][0]["id"])
        self.assertEqual(json.loads(t["content"])["committed"],False)
        self.assertIn("MOCK",ans.text)

    def test_invalid_tool_args(self):
        x=tool("preview_price_update",{"model":"Redmi K90","ram_gb":12,"storage_gb":256,"new_price_vnd":True})
        client,calls=create(cfg(),[response(x,"tool_calls"),response({"content":"Thiếu dữ liệu"})])
        client.chat([],"no price")
        result=json.loads(calls[1]["messages"][-1]["content"])
        self.assertFalse(result["success"])
        with self.assertRaises(ValueError):
            validate("arbitrary_delete",{},cfg())

    def test_disabled_catalog(self):
        c=replace(cfg(),catalog_mode="disabled")
        client,calls=create(c,[response({"content":"Chưa kết nối giá thật"})])
        client.chat([],"giá k90?")
        self.assertNotIn("get_product_price",json.dumps(calls[0]))

    def test_search_escalates_and_returns_actual_sources(self):
        initial=tool("research_product",{"query":"Redmi K90 Pro Max thông số CN"})
        bad={"content":json.dumps({"summary":"Không đủ nguồn","needs_verification":True})}
        good={"content":json.dumps({"summary":"Thông số thử nghiệm","needs_verification":False}),
              "annotations":[{"type":"url_citation","url_citation":{"url":"https://www.mi.com/specs"}}]}
        client,calls=create(cfg(),[response(initial,"tool_calls"),response(bad),
            response(good,usage={"prompt_tokens":200,"completion_tokens":30,"cost":.01,
                "server_tool_use_details":{"web_search_requests":1}}),
            response({"content":"Kết quả tra cứu"})])
        answer=client.chat([],"tra cứu K90 Pro Max")
        self.assertEqual(len(calls),4)
        self.assertEqual(calls[1]["tools"][0]["type"],"openrouter:web_search")
        self.assertEqual(calls[2]["model"],"google/gemini-3.8-flash")
        self.assertEqual(calls[2]["reasoning"]["effort"],"high")
        self.assertEqual(calls[3]["model"],"google/gemini-3.5-flash-lite")
        self.assertIn("https://www.mi.com/specs",answer.text)
        self.assertFalse(json.loads(calls[3]["messages"][-1]["content"])["verified"])
        self.assertAlmostEqual(answer.cost,.013)

    def test_vision_sends_album_images_in_one_request(self):
        result={"brand":"vivo","model":"X100s","color":"đen","ram_gb":16,"storage_gb":512,
                "possible_models":["vivo X100s"],"evidence":["mặt trước và cạnh viền khớp"],"requires_verification":False}
        client,calls=create(cfg(),[response({"content":json.dumps(result)})])
        with patch("app.modules.ai.legacy_service.download_image",side_effect=["data:image/jpeg;base64,one", "data:image/jpeg;base64,two"]):
            answer=client.chat([],"Nhận diện album",photo_urls=["https://res.cloudinary.com/1.jpg","https://res.cloudinary.com/2.jpg"])
        self.assertIn("X100s",answer.text)
        self.assertEqual(answer.text.count("Phân tích bộ ảnh"),1)
        self.assertEqual(len(calls),1)
        content=calls[0]["messages"][-1]["content"]
        self.assertEqual([item["image_url"]["url"] for item in content[1:]],
                         ["data:image/jpeg;base64,one","data:image/jpeg;base64,two"])

    def test_vision_album_splits_at_configured_limit(self):
        result={"brand":"vivo","model":"X100s","color":"đen","ram_gb":None,"storage_gb":None,
                "possible_models":["vivo X100s"],"evidence":["logo"],"requires_verification":False}
        c=replace(cfg(),vision_max_images=2)
        client,calls=create(c,[response({"content":json.dumps(result)}),response({"content":json.dumps(result)})])
        urls=[f"https://res.cloudinary.com/{i}.jpg" for i in range(3)]
        with patch("app.modules.ai.legacy_service.download_image",side_effect=[f"data:{i}" for i in range(3)]):
            answer=client.chat([],"album",photo_urls=urls)
        self.assertEqual(len(calls),2)
        self.assertEqual(answer.text.count("Phân tích bộ ảnh"),1)
        self.assertEqual(len(calls[0]["messages"][-1]["content"]),3)
        self.assertEqual(len(calls[1]["messages"][-1]["content"]),2)

    def test_vision_escalates_when_ambiguous(self):
        a={"brand":"Redmi","model":None,"color":"Trắng","ram_gb":None,"storage_gb":None,
           "possible_models":["K70","K70E"],"evidence":["logo"],"requires_verification":True}
        b={**a,"model":"Redmi K70E","possible_models":["Redmi K70E"],"requires_verification":False}
        client,calls=create(cfg(),[response({"content":json.dumps(a)}),response({"content":json.dumps(b)})])
        with patch("app.modules.ai.legacy_service.download_image",return_value="data:image/jpeg;base64,AA=="):
            result=client.chat([],"K70E",photo_url="https://res.cloudinary.com/image.jpg")
        self.assertIn("Redmi K70E",result.text)
        self.assertIn("Chưa xác định",result.text)
        self.assertEqual(calls[1]["model"],"google/gemini-3.8-flash")
        self.assertEqual(calls[0]["messages"][-1]["content"][1]["type"],"image_url")

    def test_budget_and_truncation(self):
        q=tool("get_product_price",{"model":"Redmi K90","ram_gb":12,"storage_gb":256})
        client,calls=create(cfg(),[response(q,"tool_calls")])
        with self.assertRaises(AIError) as e:
            client.chat([],"giá?",reserve=lambda:False)
        self.assertEqual(e.exception.code,"budget")
        self.assertEqual(len(calls),1)
        client,_=create(cfg(),[response(q,"length")])
        with self.assertRaises(AIError) as e:
            client.chat([],"giá?")
        self.assertEqual(e.exception.code,"incomplete")

    def test_image_url_security(self):
        for url in ("http://res.cloudinary.com/a","https://a:b@res.cloudinary.com/x",
                    "https://res.cloudinary.com:8443/x","https://res.cloudinary.com/a#fragment"):
            with self.assertRaises(MediaError):
                image_host(url)
        with self.assertRaises(MediaError):
            download_image("https://127.0.0.1/a",cfg())

    def test_source_url_no_invented_json(self):
        self.assertEqual(sources_from({"content":"https://wrong.test/"}),[])
        self.assertEqual(sources_from({"annotations":[{"url_citation":{"url":"file:///etc/passwd"}}]}),[])

if __name__=="__main__":
    unittest.main()
