import os 
import requests 

def send_zalo_message(chat_id: str, text: str): 
    bot_token = os.environ["ZALO_BOT_TOKEN"]

    url = (
        f"https://bot-api.zaloplatforms.com"
        f"/bot{bot_token}/sendMessage"
    )

    response = requests.post(
        url, 
        json={
            "chat_id": chat_id, 
            "text": text
        }, 
        timeout=15
    )

    response.raise_for_status()

    result = response.json() 

    if not result.get("ok"): 
        raise RuntimeError("Zalo senMassage failed")

    return result
    
print("Success")