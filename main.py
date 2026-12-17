chat_type = chat.get("chat_type")

# Xác thực người gửi
if sender_id != ADMIN_ID:
    return

if chat_type == "PRIVATE":
    command = text.strip()

elif chat_type == "GROUP":
    if chat_id != GROUP_ID:
        return

    mention = f"@{BOT_NAME}"

    if not text.casefold().startswith(mention.casefold()):
        return

    command = text[len(mention):].strip()

else:
    return