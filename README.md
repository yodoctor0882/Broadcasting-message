# YoDoctor broadcast (API version)

Upload an Excel/CSV of doctors, then send an approved WhatsApp template (WhatsApp Cloud API) or a personalised email (SMTP) to everyone, in batches, with live sent / delivered / read / failed status.

## Start sending today (no Meta account needed)

**Windows:** double-click `run.bat`. **Mac/Linux:** run `./run.sh`.
The first run installs everything (about a minute), then your browser opens http://localhost:5000.

Without keys in `.env`, everything is still sent for real, from your own accounts:
- **WhatsApp:** open web.whatsapp.com in the same browser and scan the QR code first. Upload your sheet, write the message, then click **Open next unsent**: the doctor's chat opens with the message typed in, you press Send, and the app ticks them off.
- **Email:** each click opens a ready email in your mail app.

Tip: first put a row with your own name and number at the top of the sheet (`contacts_template.csv` has the columns) and send to yourself to check the message.

**Both tab** sends each doctor the WhatsApp message and the email together:
- Gmail App Password in `.env`: one tap on **WhatsApp + Email** opens the WhatsApp chat and sends the email automatically at the same moment.
- No keys at all: each row has a WhatsApp button and an Email button (a browser can't open both apps from one click).
- Meta keys and Gmail both set: **Start sending** sends both to everyone automatically.

**Export contacts (.vcf)** downloads all numbers as phone contacts ("Dr. Name"). Import the file on your phone, then in WhatsApp Business create a **Broadcast list** with them and send one message to everyone at once. Only doctors who have saved your number receive broadcast-list messages.

When you add Meta keys (WhatsApp) or a Gmail App Password (email) to `.env` and restart, that channel switches to **automatic**: press **Start sending** and it sends the whole batch by itself. The badges at the top show which mode each channel is in.

## 1. Set up WhatsApp Cloud API (one time)

1. Create a Meta Business portfolio at business.facebook.com and verify the business (YoDoctor).
2. At developers.facebook.com create an app of type **Business** and add the **WhatsApp** product.
3. In **WhatsApp > API Setup** add your business phone number. Use a new number, or one you are ready to move off the regular WhatsApp app (Meta also offers keeping the WhatsApp Business app on the same number; check the options shown during setup).
4. Copy the **Phone number ID** into `WA_PHONE_ID`.
5. Create a **System user** in Business Settings, give it the app and the WhatsApp account, and generate a **permanent token** with `whatsapp_business_messaging` and `whatsapp_business_management`. Put it in `WA_TOKEN`. (The temporary token on API Setup expires in 24 hours.)
6. Add a payment method in WhatsApp Manager. Meta charges per delivered template message.
7. In **WhatsApp Manager > Message templates** create a template, category **Marketing**, for example:

   > Namaste Dr. {{1}}, I'm {{2}} from YoDoctor. Our app lets your patients book from home and see their token live, so the evening rush is easier on your clinic. Here's a 1-minute overview: {{3}}. Reply STOP if you don't want these messages.

   Wait for it to show **Approved**. In the tool, map `{{1}}` to the Name column and so on (add a column in your sheet for values like your name or the link, or use the same value in every row).

## 2. Set up email (one time)

Gmail: turn on 2-step verification, create an **App Password** (Google Account > Security > App passwords) and put it in `SMTP_PASSWORD`. Gmail allows roughly 500 emails a day from a normal account; for more, use a sending service such as Brevo, SendGrid or Amazon SES and put its SMTP details in `.env`.

## 3. Run it for real

Fill in `.env` (copy it from `.env.example`), then double-click `run.bat`.


Or by hand:

```bash
python -m venv venv
venv\Scripts\activate          # Windows   (macOS/Linux: source venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env         # macOS/Linux: cp .env.example .env   — then fill in .env
python app.py
```

Open http://localhost:5000

1. Upload the sheet and check the column mapping.
2. WhatsApp tab: type the approved template name and its language code (`en`, `hi`, `en_US` — exactly as in WhatsApp Manager), map the variables, and **Send test** to your own number.
3. Set a batch size (start with 25) and **Start sending**. Already-sent contacts are skipped, so you can run the next batch later.
4. **Export CSV** gives the status of everyone.

## 4. Delivery status and STOP replies (optional, needs a public URL)

Sent/failed works without this. To see **delivered** and **read**, and to stop messaging anyone who replies STOP:

1. Expose the app publicly, for example with `ngrok http 5000`, or deploy it (Render, Railway, a VPS).
2. In the Meta app go to **WhatsApp > Configuration > Webhook**, set the callback URL to `https://YOUR-URL/webhook` and the verify token to the value of `WA_VERIFY_TOKEN`.
3. Subscribe to the **messages** field.

## Notes

- New business numbers start with a daily limit on how many different people they can message; it rises as you send good-quality messages. Keep templates useful and only message doctors who expect to hear from you.
- The contact list and statuses are stored in `broadcast.db` (SQLite) next to `app.py`. Uploading a new sheet clears the old one.
- Don't share `.env`: it holds your token and passwords.
