# 🗂️ لوحة التحكم المركزية للمشروع (`project_hub`)

> المجلد ده هو **نقطة المرجع الوحيدة** المحدثة بالكامل (خلاصة 25 مراجعة رسمية + متطلبات الواجهة المدمجة وخيار منصة المعلمين بتاريخ 2026-12-12) لكل ما يخص المشروع وبوابة الدفع: الروابط، البرومبتات، القرارات المفتوحة والمقفولة والنهائية، النواقص، وخطة الاختبار.

---

## 🧭 خريطة ملفات المجلد

1. **[01_SITES_AND_LINKS.md](file:///d:/SMS/.binance_pay/project_hub/01_SITES_AND_LINKS.md)**
   - الترتيب النهائي المحدّث لكل المسارات والروابط (`Bcon Global`، `Paymento`، `ATLOS`، `Shieldz`، `NOWPayments`، `BTCPay`، `Whop`، `Moyasar`، `Tap`، `PayTabs/Paymes+`، `Wert`، `Paybis`، وكروت الشحن والمرفوضات مثل `Lemon Squeezy` المغلقة، `nexapay.one`، `Card2Crypto`، `PayGate.to`، `doctorSIM`، و`GiftCardKSA`).
2. **[02_PROMPTS_LIBRARY.md](file:///d:/SMS/.binance_pay/project_hub/02_PROMPTS_LIBRARY.md)**
   - رسائل المتابعة النهائية المحدّثة لبولا (شاملة النسخة المختصرة بالبلدي التي تشرح واجهة الـ 4 خانات مثل `zidPay`) وللشريك السعودي + برومبت التحقق المتخصص لأي بديل مستقبلي.
3. **[03_DECISIONS_REGISTER.md](file:///d:/SMS/.binance_pay/project_hub/03_DECISIONS_REGISTER.md)**
   - سجل القرارات الكامل المحدّث: **المقفولة نهائياً** (`Requests` / `Transaction Laundering`، كروت الشحن كـ Backend، `PayGate.to`/`Card2Crypto` للإخفاء، `nexapay.one`، `Lemon Squeezy`، `Polar.sh` للـ OSINT)، **المفتوحة الحرجة** (`[Q1..Q4]`)، و**النهائية المعمارية**.
4. **[04_GAPS_AND_TEST_PLAN.md](file:///d:/SMS/.binance_pay/project_hub/04_GAPS_AND_TEST_PLAN.md)**
   - سجل الحالة الكامل: اللي شفناه وثبت رسمياً، اللي ما شفناهوش لسه، اللي ناقص، وخطة الاختبار المرتبة من `$0` (Sandbox & Redeem check) إلى `$1–$25` (حسب البوابة المختارة).
5. **[05_LEGAL_AND_COMPLIANCE.md](file:///d:/SMS/.binance_pay/project_hub/05_LEGAL_AND_COMPLIANCE.md)**
   - الدليل القانوني الكامل: مواد نظام `PDPL` السعودي (`م/5، م/6، م/10، م/12، م/13، م/15، م/16، م/29، م/35، م/36، م/38، م/40` + **المادة 25 تقييم الأثر `DPIA`** + قرارات `SDAIA` الـ 48)، نظام التجارة الإلكترونية (`م/13` والـ 7 أيام)، تحذيرات `SAMA` و`CBE`، حظر `Stripe`/`Apple Pay`/`PCI`، قائمة التجهيز الـ `17` بنداً (`Self-Check OTP + Scoped JWT + DNS TXT + Zero-Retention + Signal, not payload`)، والأسئلة الـ `6` المكتوبة للبوابات السعودية.
6. **[06_SAUDI_SITE_BLUEPRINT_AND_TEMPLATES.md](file:///d:/SMS/.binance_pay/project_hub/06_SAUDI_SITE_BLUEPRINT_AND_TEMPLATES.md)**
   - المخطط التنفيذي للموقع السعودي النظيف لقبول `Moyasar` / `Tap` / `PayTabs`: الصفحات الست الإلزامية (`/`, `/pricing`, `/scan`, `/terms-and-refund`, `/privacy-policy`, `/opt-out`, `/contact`) + `Footer` توثيق `business.sa`، الهندسة الخلفية لـ `OTP` (`Redis HMAC-SHA256` + `Scoped JWT verified_target` لمنع `IDOR` + `Sanitizer` + `Zero-Retention`)، مسودات الشروط والخصوصية الكاملة الجاهزة لمراجعة المحامي، والضوابط الأربعة الذهبية قبل التقديم (بما فيها عزل أزرار الكريبتو عن `مدى`).

---

## 💻 الملفات التقنية الشغالة حالياً في المشروع (المسار الجذري)

- **[app.py](file:///d:/SMS/.binance_pay/app.py)** — خادم FastAPI الجاهز لتكامل `PayGate.to` (`py -3.12 -m uvicorn app:create_app --factory --host 0.0.0.0 --port 8000`). *(يظل مرجعاً تشغيلياً مهيئاً إذا تقرر اختباره؛ لكنه لا يخفي الكريبتو أو الطرف الثالث)*
- **[paygate/client.py](file:///d:/SMS/.binance_pay/paygate/client.py)** · **[paygate/config.py](file:///d:/SMS/.binance_pay/paygate/config.py)** · **[cloudflare_worker/pay_api.js](file:///d:/SMS/.binance_pay/cloudflare_worker/pay_api.js)** · **[README.md](file:///d:/SMS/.binance_pay/README.md)**

---

## 🚦 الخلاصة التنفيذية النهائية في 4 نقاط

1. **للكريبتو المباشر بدون أوراق نهائياً (للعملاء أصحاب الكريبتو فقط):** **`Bcon Global` (`1%`) / `Paymento` (`0.5%`) / `Shieldz` (`$0`) / `ATLOS`** لـ `USDT/USDC` مباشرة لمحفظتك (و`BTCPay Server` إن كان `Bitcoin/Lightning` هو الأساس).
2. **للبطاقات وApple Pay كفرد بدون شركة على دومينك:** **`Whop` (`Payment Elements`)** — مع 3 شروط حرجة: **(أ)** مصر (`Egypt`) محظورة رسمياً من سحب الكريبتو، **(ب)** إشعار `WHOP*` يظهر للمشتري، **(ج)** يحظر `data-scraping tools` و`Private detective services`، فلازم موافقة كتابية لوصف فحص أمني ذاتي (`Signal, not payload`).
3. **للحل الأنظف والأقوى للسعودية (`mada + Apple Pay + Visa`):** **الشريك السعودي (مواطن فقط) + وثيقة عمل حر متطابقة النشاط + `Moyasar` (أو `Tap`/`PayTabs` بعد إجابة الأسئلة الـ 6)** — التسوية بنكية بالريال (الاثنين/الخميس)، وموافقة مسبقة للبطاقات الدولية، ورأي محامٍ سعودي مكتوب في التستر و`PDPL` وتحويل الأرباح.
4. **شرط البقاء الإلزامي للمشروع (`OSINT`):** إيقاف البحث المفتوح عن أي شخص أو عرض تسريبات خام تماماً؛ البدء حصراً بـ **فحص ذاتي للمستخدم بعد إثبات ملكيته (`OTP`)** أو مراقبة نطاق مؤسسة بتفويض (`Enterprise`), مع تقييم `DPIA` وفق المادة `25`.
