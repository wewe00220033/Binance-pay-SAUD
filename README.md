# تكامل PayGate.to ببايثون (FastAPI) — استقبال Visa و Apple Pay للسعودية

مشروع Python جاهز للربط مع **PayGate.to** لاستقبال دفعات البطاقات و**Apple Pay** وتحويلها تلقائياً إلى محفظتك كـ **USDC (Polygon)**، مع التحقق الكامل من تواقيع الـ Callback (RSA-2048 + HMAC-SHA256) وتخزين الطلبات في SQLite.

## هيكل الملفات

- `app.py` — خادم FastAPI وصفحة اختبار الدفع (`/`) ونقاط الـ API (`/api/orders`, `/api/providers`, `/paygate/callback`).
- `paygate/config.py` — إعدادات البيئة والتحقق من عدم استخدام نطاقات `paygate.to` المشتركة المتوقفة.
- `paygate/client.py` — عميل `httpx` غير متزامن لـ `convert.php` (`SAR -> USD`)، و`wallet.php`، و`pay.php` / `process-payment.php`، و`provider-status/`، و`payment-status.php`.
- `paygate/security.py` — التحقق الصارم من توقيع PayGate.to (`X-PayGate-Signature` باستخدام المفتاح العام الرسمي `v1`) + توقيع `CallbackToken` (HMAC-SHA256) لمنع إعادة استخدام إشعار طلب لطلب آخر.
- `paygate/store.py` — حفظ الطلبات وحالات الدفع في SQLite بشكل متزامن وآمن للتكرار (Idempotent).
- `tests/test_paygate.py` — اختبارات شاملة بالـ `pytest`.

---

## خطوات التشغيل السريع

### 1. تجهيز المتطلبات من PayGate.to (مجاناً بدون KYB)
1. جهّز محفظة **Self-Custodial EVM** (مثل MetaMask أو Trust Wallet) واستخرج عنوانك (`0x...`) على شبكة **Polygon**. (لا تستخدم عنوان إيداع منصة مركزية مثل Binance مباشرة).
2. افتح دليل PayGate.to الرسمي: <https://paygate.to/white-label-api-custom-domain-guide/#dedicated-endpoint>
   - احصل على **Dedicated API Endpoint** (مثل `api-yourshop-xxxx.paygate.to`).
   - ارفع ملف `worker.js` الذي يولّده لك المعالج على حساب **Cloudflare Workers** مجاني للحصول على دومين الدفع (`https://...workers.dev` أو دومينك الخاص مثل `checkout.yourdomain.com`).

### 2. إعداد البيئة المحلية
```powershell
pip install -r requirements.txt
Copy-Item .env.example .env
```

ولّد مفتاح HMAC سري ببايثون وضعه في `PAYGATE_CALLBACK_SECRET` داخل `.env`:
```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

املأ باقي القيم في `.env`:
- `PAYGATE_API_HOST`: الـ Dedicated Endpoint الخاص بك.
- `PAYGATE_CHECKOUT_HOST`: رابط الـ Cloudflare Worker (`*.workers.dev`) أو دومين الدفع الخاص بك.
- `PAYGATE_PAYOUT_WALLET`: عنوان محفظتك `0x...` على Polygon.
- `PUBLIC_BASE_URL`: رابط HTTPS العام الذي يصل إلى هذا السيرفر (للتجربة المحلية استخدم `cloudflared tunnel` أو `ngrok`).

### 3. تشغيل السيرفر والاختبار
```powershell
uvicorn app:create_app --factory --host 0.0.0.0 --port 8000
```
ثم افتح المتصفح على `http://localhost:8000` لتجربة إنشاء فاتورة بـ `SAR` أو `USD`.

### 4. تشغيل الاختبارات الآلية
```powershell
pytest -v
```

---

## ملاحظات مهمة للسعودية وتحويل USDC إلى USDT
- **العملة المستلمة:** دفعات البطاقة تصل على شبكة **Polygon** كـ **USDC**. لتحويلها إلى **USDT**، يمكنك عمل Swap داخل محفظتك (QuickSwap / Uniswap / TrustWallet أو أداة Swap في PayGate) أو إرسالها لمنصة تداول وتحويلها (تأكد من وجود رصيد بسيط من عملة الغاز `POL` في المحفظة للتحويل).
- **اختيار المزودين:** الوضع الافتراضي عند ترك `provider` فارغاً يفتح `pay.php` (Multi-provider) ليعرض للعميل المزودين الفعالين في السعودية فقط. يمكنك أيضاً تمرير `"applepay"` أو `"topper"` أو `"moonpay"` مباشرة.
- **ملاحظة البنوك السعودية:** بطاقات **مدى** المحلية غالباً لا تعمل عبر مزودي الكريبتو الدوليين؛ يُنصح بإجراء اختبار حقيقي بمبلغ `$10–$15` ببطاقة Visa دولية وApple Pay من السعودية للتأكد من نسبة القبول.
