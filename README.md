# Thalika Studio — Story Video Builder

Burmese narrated story-video builder: Idea → Script → Voice → Visual → Assemble.

## Run

```powershell
cd C:\Users\Kyaw Htay Aung\Documents\story-video-builder
.venv\Scripts\Activate.ps1
python run_app.py
```

`run_app.py` binds `0.0.0.0:8000` and prints both addresses on startup:

- PC: `http://127.0.0.1:8000`
- Phone / other device on the same Wi-Fi: `http://<PC-LAN-IP>:8000`

The LAN URL is also shown in the sidebar of the web UI.

## ဖုန်း သို့မဟုတ် တခြားစက်ကနေ ဖွင့်နည်း (Windows Firewall)

1. PC နဲ့ ဖုန်း/တခြားစက် နှစ်ခုလုံး **Wi-Fi တစ်ခုတည်း** မှာ ချိတ်ထားပါ။
2. PC မှာ `python run_app.py` ကို run ပါ။ ထွက်လာတဲ့ `Phone / other devices: http://<PC-LAN-IP>:8000` လိပ်စာကို ဖုန်း browser ထဲ ရိုက်ထည့်ပါ။
3. ပထမဆုံးဖွင့်ချိန်မှာ Windows Firewall က **"Allow access"** မေးလာနိုင်ပါတယ်။
   - **Private networks** ကို အမှန်ခြံပေးပြီး **Allow access** ကို နှိပ်ပါ။
   - မမေးခဲ့ရင် **Windows Security → Firewall & network protection → Allow an app through firewall** ကို ဖွင့်ပြီး **Python** ကို Private (နဲ့ လိုအပ်ရင် Public) ခွင့်ပြုပါ။
4. ဖွင့်မရသေးရင် PC ရဲ့ LAN IP ကို `ipconfig` နဲ့ စစ်ပါ။ Router/guest Wi-Fi တွေမှာ device-to-device ပိတ်ထားတတ်လို့ ဖုန်းနဲ့ PC ကို main Wi-Fi တစ်ခုတည်းမှာ ထားပါ။
5. Browser ကို ဖုန်းမှာဖွင့်ပြီး Timeline၊ Edit suggestions HTML နဲ့ Export package ကို ဖုန်းပေါ်ကနေ ကြည့်/သိမ်းနိုင်ပါတယ်။

## Export package (external CapCut edit)

Assemble စာမျက်နှာက **📦 Export package** ကို နှိပ်ရင် ZIP တစ်ခုတည်းထဲမှာ အောက်ပါတွေ ရပါတယ်:

- `images/001.jpg …` — serial အမှန်အတိုင်း စီထားတဲ့ ပုံများ
- `narration.mp3` — အသံဖိုင်
- `edit-suggestions.html` — ဖုန်းနဲ့ဖတ်လို့ရတဲ့ edit suggestion စာမျက်နှာ
- `thumbnail.jpg` — YouTube thumbnail အတွက် JPG
- `music-guide.txt` — CapCut Audio library ကနေ copyright-free ဂီတရွေးနည်း လမ်းညွှန် (ဒီ app မှာ ဂီတဖိုင် မပါသေးပါ။ ဟန်ပြုအသံ မထုတ်ပါ။)

## Zip upload rules

ပုံ zip ထဲက filename တွေမှာ serial prefix (`001_...jpg` သို့မဟုတ် `001.jpg`) ပါရပါမယ်။ Serial ပျောက်နေရင်၊ ထပ်နေရင် သို့မဟုတ် serial မပါတဲ့ descriptive filename ရှိရင် app က ရှင်းတဲ့ error ပြပြီး လက်ရှိပုံများကို မပြောင်းဘဲ ရပ်ထားပါတယ်။

## Tests

```powershell
python -m pytest -q
```
