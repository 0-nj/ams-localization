# AMS — Arabic Subtitle Localization for Anime, Movies & Series (`ams-localization`)

مهارة لمساعدات الذكاء الاصطناعي (Claude / Gemini / غيرها) لترجمة ملفات الترجمة **`.srt` و`.ass` و`.vtt`** إلى العربية الفصحى المبسطة. تتولى المهارة كل ما حول الترجمة: جلب الترجمة، وفحص جودتها، ومزامنتها مع الفيديو، وضغطها لتوفير التوكنز، والاستئناف عند الانقطاع، وتثبيت اتجاه النص العربي، وفحص الأخطاء بعد الترجمة، ولقطات للتحقق البصري. **الترجمة نفسها يقوم بها نموذج الذكاء الاصطناعي** باتباع `SKILL.md`.

> English summary: an AI-assistant skill for Arabic subtitle localization (SRT/ASS/VTT). Scripts handle fetching, auditing, pre-translation video sync, token-saving packing with resume, RTL anchoring, post-translation QA (incl. gender/number checks against a Spanish/Portuguese reference subtitle) and visual contact sheets. The translation itself is done by the AI model following `SKILL.md`. Start with `python scripts/self_test.py`.

---

## 1. المتطلبات

| الأداة | ضرورية؟ | لماذا |
|---|---|---|
| Python 3.8+ | **ضرورية** | كل السكربتات. لا تحتاج مكتبات خارجية |
| numpy (`pip install numpy`) | اختيارية | المُحاذي المدمج (`scripts/sub_align.py`) يعيد توقيت ترجمة مساعدة لا يطابق توقيتها الإنجليزية دون alass. بدونها تُستعمل alass إن وُجدت، وإلا بقي الملف كما هو |
| ffmpeg + ffprobe (بنسخة فيها libass) | **ضرورية للتحقق البصري** | صورة اللقطات، واستخراج الترجمة من MKV/MP4 |
| محرك مزامنة: lapse (الأفضل في اختباراتنا) أو `pip install ffsubsync` أو alass أو AutoSubSync | موصى بها | بوابة المزامنة قبل الترجمة |
| مفاتيح API: SubDL، SubSource، TMDB | اختيارية | جلب الترجمات وقوائم الشخصيات تلقائياً. AniList لا يحتاج مفتاحاً |
| خط عربي مثبت (افتراضياً Dubai) | لملفات `.ass` | يُستبدل به الخط اللاتيني في أنماط الحوار |

## 2. التثبيت (يمكن أن يتولاه مساعدك الذكي)

1. انسخ مجلد `ams-localization` إلى مجلد المهارات عند مساعدك.
2. انسخ `ams_config.example.json` إلى `ams_config.json` في جذر المهارة.
3. ثبّت ffmpeg ومحرك مزامنة، ثم:
   - ضعها في مجلد `bin/` داخل المهارة، **أو** على الـ PATH، **أو** اكتب مساراتها في `ams_config.json` ← `"tools"`.
   - المهارة تبحث بهذا الترتيب: الإعداد، ثم `bin/`، ثم الـ PATH.
4. (اختياري) أنشئ ملف المفاتيح بصيغة `api_keys.example.json` في المسار المكتوب في `"api_keys_file"` (الافتراضي `~/.ams/api_keys.json`)، أو استخدم متغيرات البيئة `SUBDL_API_KEY` و`SUBSOURCE_API_KEY` و`TMDB_API_KEY` و`TMDB_BEARER_TOKEN`.
   **لا تضع ملف المفاتيح داخل مجلد المهارة** حتى لا يُنشر معها.
5. شغّل الاختبار الذاتي:
   ```
   python scripts/self_test.py
   ```
   كل سطر `PASS` يعني أن الجزء يعمل، و`SKIP` أداة اختيارية غير موجودة، و`FAIL` شيء يجب إصلاحه، مع سطر يشرح الحل. ولمساعد ذكي استخدم `--json`.

**نص جاهز تعطيه لمساعدك:**
> ثبّت مهارة ams-localization: اقرأ README.md، وانسخ ams_config.example.json إلى ams_config.json، وابحث عن ffmpeg ومحرك مزامنة على جهازي واكتب مساراتهما في "tools" إن لم يكونا على الـ PATH، وأنشئ ملف المفاتيح إن أعطيتك مفاتيح، ثم شغّل scripts/self_test.py وأخبرني بأي FAIL.

## 3. سير العمل (ما يفعله المساعد خطوة بخطوة)

| # | الخطوة | الأمر |
|---|---|---|
| 1 | جلب الترجمة الإنجليزية + مرجع إسباني/برتغالي | `ams_subtitle_fetcher.py --query "<العنوان>" --video <الفيديو> [--season N --episode N] --download-top 2 --with-oracle` |
| 2 | فحص جودة المصدر | `subtitle_quality_audit.py <en.srt>` |
| 3 | قائمة الشخصيات وجنسها | `metadata_fetcher.py "<العنوان>" --year <السنة>` ← راجع `candidates` |
| 4 | **المزامنة قبل الترجمة (بوابة)** | `ams_sync.py <video> <en.srt> --oracle <es.srt>` |
| 5 | مطابقة المرجع للجنس والعدد | `dual_source_matcher.py <en.synced.srt> <es.synced.srt> --out oracle.json` |
| 6 | الضغط إلى دفعات مشاهد | `wire_packer.py pack <en.synced.srt> --out-dir work --dossier characters_dossier.json` |
| 7 | الترجمة دفعةً دفعة | المساعد يكتب `work/batches/batch_NNN.ar.txt`، و`wire_packer.py status work` يبيّن الناقص والتالي |
| 8 | الإنهاء | `wire_packer.py finish work <out.ar.srt>` |
| 9 | الفحص بعد الترجمة | `arabic_post_qa.py <out.ar.srt> --source <en> --oracle <es> --glossary glossary.json --review-csv review.csv` |
| 9ب | **مراجعة المشاهد: من يكلّم من** | `scene_review.py prepare <out.ar.srt> --source <en> --oracle <es> --dossier characters_dossier.json --out scene_review` ← المساعد يملأ `batch_NNN.answer.jsonl` ← `scene_review.py check scene_review` ← أصلح `scene_review.csv`، وأجب عن أسئلة `av_questions.csv` |
| 10 | التحقق البصري | `qa_contact_sheet.py <video> <out.ar.srt> --review-csv review.csv` |
| 11 | بعد تعديلك اليدوي | `rtl_fix.py <out.ar.srt> --in-place`، ثم `diff_learner.py learn …` لتتعلم المهارة من تصحيحاتك |

- **المواسم:** مجلد عمل لكل حلقة داخل مجلد الموسم، و`wire_packer.py status <مجلد_الموسم>` يعرض تقدم كل الحلقات.
- **الانقطاع:** إعادة `pack` على المصدر نفسه تستأنف ولا تمسح شيئاً.

## 4. الإعدادات (`ams_config.json`)

| المفتاح | الافتراضي | المعنى |
|---|---|---|
| `max_cpl` / `max_lines` | 40 / 2 | الحد الأقصى للحروف في السطر، وعدد الأسطر |
| `target_cps` / `max_cps` | 17 / 19 | سرعة القراءة المستهدفة والقصوى (حرف/ثانية) |
| `dialogue_dash_position` | `"start"` | موضع شرطة المتحدث: `"start"` أول السطر (يمين، المعيار المتعارف عليه)، أو `"end"` آخره (يسار، بجانب ؟ و!) |
| `allow_dialect` | false | السماح بالعامية دون إنذار |
| `latin_allow` | OK، CEO… | كلمات لاتينية مسموحة في النص العربي |
| `banned_phrases` / `dialect_phrases` | [] | عبارات إضافية يعلّمها الفاحص |
| `sign_styles` | sign، os، on top… | أسماء أنماط `.ass` التي تُعامل كلوحات |
| `ass_dialogue_font` / `ass_sign_font` / `ass_font_scale` | Dubai / Dubai Bold / 1.3 | الخط العربي البديل، وتكبير أنماط الحوار فقط |
| `sync_max_shift_spread` | 90 | أقصى تفاوت (ثانية) في الإزاحة على امتداد الفيلم قبل اعتباره نسخة مختلفة |
| `tools` | "" | مسارات الأدوات الخارجية، والفارغ = بحث تلقائي |
| `api_keys_file` / `user_prefs_path` | `~/.ams/…` | ملف المفاتيح، وملف تفضيلاتك التي يتعلمها `diff_learner` |

**اختيارات أسلوبية تختلف عن دليل Netflix للعربية:** تمنع المهارة النقطة في آخر السطر، وتستخدم 40 حرفاً و19 حرفاً/ثانية. أما Netflix فيستخدم النقطة، و42 حرفاً، و20 حرفاً/ثانية للكبار. غيّرها في الإعداد إن أردت مطابقة الدليل.

## 5. ما يكشفه الفاحص وما لا يكشفه — اقرأ هذا

- **يكشف بثقة:** الطول والسرعة، والترقيم غير المثبت، والعامية والركاكة، والنفي الضائع، والأسماء المحرّفة، والكسر بعد حرف جر. ويكشف تعارض الجنس والعدد **حين يصرّح المرجع الإسباني** بهما (`estoy segura`، `sabes`، `vosotros`)، والمثنى الضائع.
- **لا يكشف:** أخطاء «من يكلم من» حين لا يكشف المرجع الجنس (`tú`). وهذه أكثر أخطاء الجنس شيوعاً، وتتجمع في مشاهد كاملة.
  - في اختباراتنا على فيلمين: التقط الفاحص نحو نصف أخطاء الجنس والعدد، بلا إنذارات كاذبة تقريباً. والباقي وُجد بمراجعة المشاهد.
  - **راجع المشاهد التي فيها مخاطَب** (خاصة المجموعات والألعاب والمناجاة)، ولا تكتفِ بالأسطر المعلّمة.
- **المرجع الإسباني المنحرف زمنياً** يُصحَّح تلقائياً (التمدد والإزاحة). وإذا كان من نسخة مختلفة تُعطَّل فحوصه مع تحذير.

## 6. أخطاء شائعة وحلها

| الرسالة | المعنى | الحل |
|---|---|---|
| `unsynced_source` | مررت الملف الأصلي وتوجد نسخة متزامنة | ترجم الملف `.synced` المذكور |
| `sync_failed` / `different_cut` | التوقيت يتفاوت على امتداد الفيلم | الترجمة من نسخة أخرى: اجلب إصداراً يطابق الفيديو |
| `source_changed` | المصدر تغيّر بعد الضغط | مجلد عمل جديد، أو `--force-new` (يؤرشف القديم) |
| `unpack_report.json` / الرمز 2 | أرقام ناقصة أو وسوم ضائعة في الترجمة | أصلح الأسطر المذكورة ثم أعد `finish` |
| `oracle_warning` / `oracle_unaligned` | المرجع الإسباني لا يطابق المصدر | زامن الملفين مع الفيديو (`ams_sync.py --oracle`) أو تخلَّ عن المرجع |
| مربعات بدل الحروف في `.ass` | الخط العربي غير مثبت | ثبّت الخط أو غيّر `ass_dialogue_font`، وأرفقه مع MKV عند التوزيع |

## 7. محتويات المجلد

```
SKILL.md                     تعليمات المساعد (سير العمل والقواعد)
README.md                    هذا الملف
ams_config.example.json      قالب الإعداد  ← انسخه إلى ams_config.json
api_keys.example.json        قالب المفاتيح ← انسخه خارج مجلد المهارة
references/                  القواعد اللغوية، ودليل تنسيق .ass
scripts/
  self_test.py               الاختبار الذاتي
  ams_common.py              المكتبة المشتركة (التحليل، والإعداد، والمحاذاة)
  ams_subtitle_fetcher.py    الجلب من SubDL/SubSource والاستخراج من الفيديو
  subtitle_quality_audit.py  فحص جودة المصدر
  metadata_fetcher.py        الشخصيات من TMDB/AniList
  ams_sync.py                المزامنة وبوابة ما قبل الترجمة
  dual_source_matcher.py     مطابقة المرجع الإسباني/البرتغالي
  wire_packer.py             الضغط، والدفعات، والاستئناف، والإنهاء
  arabic_post_qa.py          الفاحص بعد الترجمة
  gender_number_checks.py    فحوص الجنس والعدد
  qa_contact_sheet.py        صورة اللقطات
  rtl_fix.py                 تثبيت الاتجاه وموضع الشرطة لملف جاهز
  diff_learner.py            التعلّم من تصحيحاتك
bin/                         (اختياري) ضع هنا ffmpeg / lapse / alass
```

## 8. بعد أي تعديل على السكربتات
شغّل `python scripts/self_test.py`. إذا كان أي سطر `FAIL`، فالتعديل كسر شيئاً كان يعمل.
