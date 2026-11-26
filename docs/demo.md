# Demo walkthrough — Innovative Ai CRM

Audience: jo bhi is CRM ko kisi client/showroom owner/travel agency ko dikha raha hai, ya khud explore kar raha
hai. Yeh ek **live demo script** hai — har step mein exact kya type karna hai, kahan click karna hai, aur kya
dikhna chahiye, saath mein ek **offline** moment jo "no internet needed" ka wo hi claim live prove karta hai jo
marketing page pe hai.

Demo data 100% fictional hai (`manage.py seed_demo`) — koi real customer, real phone number ya real paisa nahi
hai. Phones `+919000000xxx` block mein hain, isliye agar demo ke beech koi number dikhe, bata dena ki yeh demo
data hai.

## 1. Pehle ek baar setup (5 minute)

```bash
cp .env.example .env        # DJANGO_SECRET_KEY aur DATABASE_PASSWORD set karo
uv run python manage.py migrate
uv run python manage.py setup_business --business "Demo Mobiles" --owner owner
uv run python manage.py seed_demo
uv run python manage.py runserver 127.0.0.1:8000
```

`seed_demo` khud refuse kar dega agar database mein already customers hain (real data ke saath mix nahi hoga),
aur yeh sirf dev settings (`DEBUG=True`) ya `CRM_ALLOW_DEMO_SEED=true` wale install pe chalta hai — kabhi bhi
kisi customer ke live server pe nahi.

Seeding ke baad terminal pe yeh line dikhegi:

```
Demo data loaded: 26 customers, 26 enquiries, 6 sales, 4 bookings, 7 payments, 18 follow-ups, 2 pipelines
Demo logins were written to .demo-credentials (git-ignored).
```

Har staff member ka username/password `.demo-credentials` file mein hai (project root, mode 600, kabhi git mein
commit nahi hota) — file kholo aur sab logins wahan se le lo. Owner ka username hamesha `owner` hota hai.

**Note:** passwords har run pe naye (random) generate hote hain, isliye yeh doc koi password hard-code nahi
karta — demo se pehle `.demo-credentials` zaroor khol ke dekh lena.

Seed deterministic hai (fixed random seed) — isliye har run mein **customer names, products, destinations aur
amounts same rahenge**, bas follow-up ki exact date/time aaj ke din ke relative se badlegi (jaise "overdue by 2
din" hamesha sahi rahega, chahe aaj koi bhi tareekh ho).

## 2. Demo script — role: Owner

Login: `owner` / (password from `.demo-credentials`) → `http://127.0.0.1:8000`

### Scene 1 — Dashboard (first impression)

Login hote hi **Dashboard** khulta hai. Owner yahan apna poora business ek nazar mein dekhta hai — follow-ups
due/overdue, open enquiries, aaj ke sales. Point out karo:

- Yeh ek hi business mein **do industries chal rahi hain** — Showroom (mobile retail) aur Tour & Travel — har
  ek apni alag pipeline aur apne fields ke saath. "Aapka business jo bhi ho, preset usi ke hisaab se set hota hai."
- Sidebar role ke hisaab se badalta hai. Owner ko sab kuch dikhta hai:
  **Work** — Dashboard · Customers · Follow-ups · Enquiries · Pipeline board · Duplicate review · Assistant.
  **Reports** — Business dashboard · Import CSV. **Team** — Staff · Branches. **Owner** — Pipelines ·
  Business settings · **Audit history**.
  Sales staff ko **Reports** aur **Owner** section bilkul nahi dikhte, aur "Staff" ki jagah apna **"My account"**
  dikhta hai — yeh scene 10 mein live dikhayenge.

### Scene 2 — Customers aur duplicate check

**Customers** par click karo. Tagline dikhega: *"Search by phone number first to avoid duplicates."*

- Search box mein koi bhi existing customer ka phone number ka hissa type karo (jaise `000017`) — list filter ho
  jayegi. Yeh dikhao: *"Staff ko pura number yaad nahi rakhna, 4-5 digit se bhi mil jaata hai."*
- **Add customer** button click karo, ek naya customer banao apne demo ke liye (asli naam/phone mat daalna —
  koi bhi fictional number, jaise `9000099999`).
- Usi customer ka phone number dusri baar try karo add karne ko → CRM duplicate warning dega. *"Ek hi customer
  do baar nahi banta — sales staff se galti se bhi duplicate nahi banta."*

### Scene 3 — Enquiries aur Pipeline board (Showroom)

**Enquiries** par jao, phir **Pipeline board** button click karo. Yeh poora showroom pipeline columns mein
dikhega — New → Negotiation → Demo → Won/Lost.

Live data mein yeh dikhega (names/products exact rahenge, dates relative):

| Customer | Product | Stage | Follow-up |
|---|---|---|---|
| Aarav Chopra | Pixel 9 | Negotiation | **Overdue** — "Share EMI options" |
| Divya Menon | OnePlus 13 | Negotiation | **Overdue** — "Share EMI options" |
| Siddharth Bose | Redmi Note 14 | Demo | **Due today** — "Confirm colour and stock" |
| Nisha Desai | iPhone 15 | Demo | **Due today** — "Confirm colour and stock" |
| Riya Reddy | iPhone 15 | New | Follow-up kal complete hua tha ("Will visit with family on Saturday") |

**Aarav Chopra (Pixel 9) kholo** — card pe "Overdue" badge dikhega. Yeh ek real negotiation scenario hai: customer
EMI options maang raha hai, follow-up miss ho gaya. Yahan dikhao:

- Lead detail page pe timeline — kab enquiry aayi, kab stage change hua, sab audit ho raha hai.
- **Follow-up card** — "Share EMI options" ko complete karo: outcome choose karo (jaise *Interested*), note
  likho, aur agla follow-up date set karo. Submit karte hi button **"Save & complete follow-up"** kehta hai —
  yeh ek click mein purana follow-up close karta hai aur naya schedule karta hai.

### Scene 4 — Follow-ups list (sab kuch ek jagah)

**Follow-ups** par jao. Tabs milenge — *Today / Overdue / Upcoming*. Yahi list pura team subah dekh ke apna din
plan karta hai.

- **Overdue** tab: Aarav Chopra, Divya Menon jaise leads (jo abhi complete nahi kiye) yahan dikhenge.
- **Today** tab: Siddharth Bose, Nisha Desai ("Confirm colour and stock").
- Riya Reddy ka row dikhao jahan ek call **aaj hi complete hua** dikhega — outcome "Interested", note "Will
  visit with family on Saturday." — yeh dikhata hai ki jo follow-up complete hota hai uska record permanently
  save rehta hai, delete nahi hota.

### Scene 5 — Ek sale close karna

Ek "Demo" ya "Negotiation" stage ka lead kholo (jaise Varun Menon — Pixel 9, ya Aarav Shah — OnePlus 13) aur:

1. **"Close this enquiry"** card mein **"Close as won (sale)"** click karo.
2. Amount confirm karo, won date set karo → sale ban jaata hai.
3. Deal page pe **payment add karo** — amount, method (UPI/Cash/Card/Bank/Cheque), reference number. Pending
   balance automatically calculate hota hai agar poora amount nahi diya.

Already-closed examples bhi hain: **Ishaan Gupta** (iPhone 16, won + full payment ek hi baar mein) aur
**Simran Bose** (Galaxy S25, lost — note: "Customer compared online prices.") — dono kholo aur dikhao ki closed
enquiries ka bhi pura history/reason save rehta hai, delete nahi hota.

### Scene 6 — Tour & Travel: quote se booking tak

Same CRM, **Enquiries → pipeline switch karo → Tour & Travel**. Yeh dusra business vertical hai, bilkul alag
fields ke saath (destination, dates, travellers, budget).

Walk through karo:

- **Ishaan Menon — Manali**: naya enquiry, follow-up overdue ("Ask preferred hotel category"). Abhi koi quote
  nahi diya.
- **Riya Mehta — Kerala**: "Requirements Collected" stage, aaj follow-up due (WhatsApp — "Send options").
- **Pooja Iyer — Dubai** ya **Harsh Bose — Kashmir**: quote already share ho chuka hai, customer se response ka
  wait hai. Lead kholo, **"Update quote"** dikhega (agar change karna ho) — yahi button naye enquiry pe
  **"Record quote shared with customer"** kehta hai.
- **Neha Shah — Manali**: bhi quote-shared stage mein hai. Isi par **live Confirm Booking demo karo**:
  1. Lead detail → **"Confirm booking"** button.
  2. Booking reference, agreed amount, trip dates, travellers, booking date bharo → submit.
  3. Ab ek **payment add karo** (jaise 30% advance) → dikhega "paid ₹X of ₹Y", baaki **pending balance** apne
     aap calculate hoga.

Already-booked examples (travel ka pura lifecycle dikhane ke liye):

| Customer | Trip | Status |
|---|---|---|
| Vivaan Bose | Andaman | Confirmed, **fully paid** (2 payments — advance + balance) |
| Nisha Kulkarni | Rajasthan | Confirmed, advance paid, **₹37,800.00 pending** |
| Divya Iyer | Singapore | Confirmed, advance paid, **₹84,000.00 pending** |
| Kabir Reddy | Ooty | **Cancelled** ("Customer had a medical emergency") — payment history phir bhi safe hai |
| Arjun Mehta | Kerala | **Lost** — "Trip moved to next year" (postponed) |

Kabir Reddy ka booking kholo: cancel hone ke baad bhi uska advance payment record delete nahi hua — *"Cancel
hone par bhi aapka financial record kabhi gayab nahi hota."*

### Scene 7 — Business dashboard aur CSV export

**Business dashboard** (sidebar → Reports) par jao — owner/manager hi yeh dekh sakte hain, sales staff nahi.
Yahan milega: branch-wise aur staff-wise sales, win rate, pipeline funnel, aur ek alag **"Tour & Travel"**
section — "Upcoming departures (30 days)", "Pending balances on active bookings", "Quotes awaiting response",
"New travel enquiries". Upar do buttons hain —
**"Export enquiries (CSV)"** aur **"Export sales (CSV)"** — jo bhi filter (date range, branch, staff) laga ho
usi ke saath Excel-ready file nikal dete hain.

### Scene 8 — CSV import (existing Excel list laana)

**Import CSV** par jao. Dikhao ki agar client ke paas already Excel mein customer list ho, wo seedha import ho
sakti hai. Sample header (CSV mein exactly yeh columns chahiye):

```
name,phone,branch,assigned_to,source,looking_for,next_followup,destination,travel_start,travel_end,travellers,budget
```

Chhota sample file banao aur upload karo — **preview page** row-by-row dikhayega: koi error hai, koi duplicate
phone hai, kya import hoga kya skip hoga. Confirm karne tak kuch save nahi hota — *"Pehle dikhega kya galat hai,
phir hi aap confirm karte ho."*

### Scene 9 — Built-in Assistant (sabse accha "wow" moment)

**Assistant** par jao. Top pe badge dikhega: **"Rule-based · offline"** — yeh important hai, saaf bata do ki
*"isme koi AI model/ChatGPT jaisa kuch nahi hai, yeh fix rules se aapka hi CRM data padh ke jawab deta hai, aur
internet ki zaroorat bilkul nahi hoti."*

6 chips (buttons) milenge:

- Which follow-ups are overdue?
- Which leads have had no activity this week?
- What are my next actions?
- Which open enquiries have no follow-up?
- Which trips depart this week?
- Which active bookings have a pending balance?

**"Which active bookings have a pending balance?"** chip click karo — exact answer aana chahiye:

| Customer | Detail | Pending |
|---|---|---|
| Nisha Kulkarni | Rajasthan · paid ₹16,200.00 of ₹54,000.00 | ₹37,800.00 |
| Divya Iyer | Singapore · paid ₹36,000.00 of ₹1,20,000.00 | ₹84,000.00 |

Har answer ke neeche ek line hoti hai **"How this was worked out: ..."** — rule explain karta hai. Phir free-text
box mein khud type karo — *"overdue follow ups"* ya *"pending payments"* — same jawab aayega, keyword matching se.
Yeh dikhata hai ki answer hamesha explainable hai, kisi "black box AI" jaisa guess nahi.

### Scene 10 — Role switch: Manager aur Sales staff

Logout karo, ab **`demo.amit`** (Sales Staff) se login karo:

- Dashboard aur Customers list sirf **apne khud ke customers** dikhayega — Aarav Chopra jaisa customer jo
  `demo.amit` ko assign nahi hai, usko nahi dikhega.
- Sidebar mein **Reports** aur **Owner** section poore gayab hain — "Business dashboard", "Pipelines",
  "Audit history" kuch bhi nahi dikhta. "Staff" ki jagah apna hi **"My account"** page dikhta hai.

Ab **`demo.manager`** se login karo:

- Yeh apni branches (Main + Andheri) ka pura data dekh sakta hai — apne sales staff ka bhi, aur "Business
  dashboard" bhi dikhta hai. Lekin sidebar mein **Owner** section (Pipelines, Business settings, Audit history)
  ab bhi nahi dikhega — yeh sirf owner ke liye hai.

Wapas **`owner`** se login karo aur **Audit history** par jao — upar jo bhi actions tumne kiye (follow-up
complete, sale close, payment add) sab yahan log hain, kiske dwara, kab — poore business ka audit trail, sirf
owner ko.

*"Owner ko sab dikhta hai, Manager ko apni branch, Sales staff ko apne customers — yeh koi setting nahi hai,
system khud enforce karta hai."*

## 3. The offline step (sabse zaroori demo moment)

Yeh wahi claim hai jo marketing page pe hai — ab live prove karo:

1. Owner ya sales staff ke login par wapas jao, kisi bhi page pe raho (jaise Follow-ups list).
2. **Internet/Wi-Fi band kar do** (laptop ka Wi-Fi off, ya router ka WAN cable nikaal do — office LAN connected
   rakho). Agar sirf apne laptop pe dev server chala rahe ho, Wi-Fi/mobile data off karna kaafi hai.
3. Page reload karo, ek naya note/follow-up add karo, customer search karo — **sab kaam karta rahega**, kyuki
   CRM aur database dono local server/LAN pe hain, kisi cloud API ko call nahi karte.
4. Assistant pe wapas jao, ek question puchho — wahan bhi jawab aayega, offline hi.
5. Internet wapas on karo — kuch bhi change nahi hua, CRM ko kabhi zaroorat hi nahi thi.

Agar yeh ek real on-premise install (`docs/installation.md`) par demo ho rahi hai, to office ka **poora internet
connection** bandh kar sakte ho (router ka WAN port) — staff ke sabhi devices LAN pe CRM use karte rahenge, sirf
internet wali chizein (jaise email) nahi chalengi. Yahi offline install Ubuntu 24.04 container mein automated
test se bhi verify hota hai (`ops/test/run_docker_test.sh`, phase 7) — har install `--network none` ke andar hi
chalta hai.

## 4. Demo khatam karne ke baad

- **Reset for the next demo** (sab data delete karke fresh seed):
  ```bash
  uv run python manage.py seed_demo --reset
  ```
  Yeh business ka naam type karne ko kahega confirm karne ke liye (ya `--yes` scripted resets ke liye). Yeh sirf
  demo/dev database par chalao, kisi real customer ke data wale server par kabhi nahi.
- Agar demo ke beech koi naya follow-up/payment add kiya tha jo ab nahi chahiye, usko manually delete karne ki
  zaroorat nahi — next `--reset` sab clean kar dega.
- `.demo-credentials` file kisi ke saath share mat karo (gitignored hai, isliye repo mein commit bhi nahi hoga).

## 5. Agar kuch atka

| Problem | Fix |
|---|---|
| "This database already has customers" error | Yeh demo DB nahi hai — real data wale server par `seed_demo` mat chalao. Ek alag dev database banao. |
| Login nahi ho raha | `.demo-credentials` file dobara kholo — password har seed run par naya banta hai. |
| Dashboard khaali dikh raha hai | Shayad `--reset` ke time flush ho gaya aur seed dobara nahi chala — `seed_demo` phir se chalao. |
| "Demo seeding is disabled here" | Production settings (`DJANGO_SETTINGS_MODULE=config.settings.prod`) use ho rahi hain bina `CRM_ALLOW_DEMO_SEED=true` ke — yeh safety hai, kisi customer ke live server par yeh flag kabhi set na karo. |

Reference: `apps/leads/management/commands/seed_demo.py` (poora demo data yahan se generate hota hai, seed
`--seed` flag se reproduce ho sakta hai), `docs/installation.md` (real on-premise install ke liye),
`docs/architecture.md` (role/permission model).
