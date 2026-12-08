STUDYFLOW AI — TELEGRAM STUDY BOT

1. Create a Telegram bot with @BotFather and copy its token.
2. Rename .env.example to .env and add your BOT_TOKEN.
3. For real AI explanations, also add AI_API_URL, AI_API_KEY and AI_MODEL for an OpenAI-compatible API provider. Without these, the bot runs in demo mode.
4. Install dependencies: pip install -r requirements.txt
5. Start: python bot.py

The SQLite database is stored in studyflow.db. Keep .env private and do not share your bot token or API key in chats or screenshots.

Subjects include English and Chinese. Language lessons are designed to include vocabulary, grammar, translation and reading; Chinese lessons include simplified characters and pinyin with tones.\n\nThe project is a starter version: test the flows before sharing it with other users. A hosting service must keep the Python process running for the bot and daily cards to work.
\nNOTEBOOK MATERIAL CHECK:\nFor English and Chinese, learners can type the vocabulary/rules covered in class or send a notebook photo. Photo reading requires an image-capable model/API compatible with the configured chat-completions endpoint. The bot then creates a personalized question and stores the answer and result in the progress history.\n

VOICE PRONUNCIATION PRACTICE:
For English and Chinese, learners can choose “Проверить произношение”, read a short phrase aloud and send a Telegram voice message. Configure AI_TRANSCRIBE_URL and AI_AUDIO_MODEL for an OpenAI-compatible audio transcription service. If omitted, the bot derives the transcription endpoint from AI_API_URL and uses whisper-1. The result compares recognized text with the target phrase; it does not provide precise phoneme, accent, or Chinese tone scoring. Check that your AI provider supports the audio transcription endpoint and model.
