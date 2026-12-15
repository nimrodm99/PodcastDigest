# daily-podcast-digest 🎧

אוטומציה חסכונית בטוקנים לסיכום יומי של פרקי פודקאסטים מ-**Pocket Casts** (באמצעות קובץ OPML) ומערוצי **YouTube** נבחרים, כולל סיכום מובנה בעברית ושליחת מייל HTML יומי מותאם למובייל (RTL).

---

## איך המערכת חוסכת בטוקנים ובעלויות?
1. **סינון מטא-דאטה מקדים (אפס עלות):** דילוג על פרקים קצרים מ-`MIN_DURATION_MINUTES` (ברירת מחדל: 7 דקות), ארוכים מ-`MAX_DURATION_MINUTES` (180 דקות), או בעלי מילות מפתח כמו `פרומו`, `שידור חוזר`, `Trailer`.
2. **שער רלוונטיות אופציונלי (`ENABLE_RELEVANCE_GATE=true`):** שליחת כותרת + תיאור קצר ל-`gemini-2.5-flash` כדי להחליט `PROCESS` או `SKIP` לפני הורדת אודיו.
3. **חיפוש תמליל ב-YouTube (חוסך ~85% מהטוקנים):** גם עבור פרקי RSS מ-Pocket Casts, המערכת מחפשת את הפרק ב-YouTube (ללא הורדה), מוודאת התאמת כותרת (דמיון >= 0.65), ואם קיימות כתוביות (`he` או `en`) — מסכמת מהטקסט במקום מהאודיו.
4. **גיבוי אודיו דחוס:** אם אין תמליל ב-YouTube, האודיו יורד לתיקייה זמנית, נדחס במהירות עם `ffmpeg` למונו קל (`-ac 1 -ar 16000 -b:a 24k`), מועלה ל-Gemini ונמחק אוטומטית מהדיסק ומהענן בסיום (`finally`).

---

## שלב 1: התקנה

ודאו שמותקן Python 3.10+ (ומומלץ גם `ffmpeg` במערכת לדחיסת אודיו מהירה):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

---

## שלב 2: ייצוא המנויים מ-Pocket Casts (OPML)

1. היכנסו לאפליקציית **Pocket Casts** (במובייל או בדפדפן).
2. עברו ל-**Profile** (פרופיל) ← גלגל שיניים **Settings** (הגדרות).
3. בחרו **Import & Export** ← **Export OPML**.
4. שמרו את הקובץ בשם `subscriptions.opml` בתיקיית הפרויקט.

### הוספת ערוצי YouTube (אופציונלי)
צרו קובץ בשם `youtube_channels.json` בתיקיית הפרויקט (למשל עם Channel ID או כתובת ערוץ):
```json
[
  { "name": "Lex Fridman", "channel_id": "UCSHZKyawb77ixDdsGog4iWA" },
  { "name": "Some Channel", "url": "https://www.youtube.com/@somehandle" }
]
```

---

## שלב 3: הגדרת מפתחות API וקובץ `.env`

העתיקו את `.env.example` לקובץ חדש בשם `.env`:

```powershell
Copy-Item .env.example .env
```

ערכו את `.env` ומלאו:
- **`GEMINI_API_KEY`**: צרו מפתח חינמי/בתשלום ב-[Google AI Studio](https://aistudio.google.com/apikey).
- **`GMAIL_USER`** ו-**`RECIPIENT_EMAIL`**: כתובת ה-Gmail השולחת והכתובת שתקבל את הסיכום.
- **`GMAIL_APP_PASSWORD`**: סיסמת אפליקציה של Google (לא הסיסמה הרגילה של החשבון!):
  1. היכנסו ל-[myaccount.google.com/security](https://myaccount.google.com/security).
  2. ודאו שמופעל אימות דו-שלבי (2-Step Verification).
  3. חפשו **App passwords** (סיסמאות לאפליקציות), צרו סיסמה חדשה עבור `Podcast Digest`, והעתיקו את הקוד בן 16 התווים ל-`GMAIL_APP_PASSWORD`.

---

## שלב 4: הרצה ראשונית ובדיקה

1. **סימון כל הפרקים הקיימים כ"נקראו" (מומלץ מאוד בהרצה ראשונה!):**
   כך תימנעו מסיכום של פרקים ישנים, ומההרצה הבאה יסוכמו רק פרקים חדשים שיצאו ב-24 השעות האחרונות:
   ```powershell
   python main.py --init-state
   ```

2. **הרצת ניסיון יבשה (`--dry-run`) ללא עלות טוקנים וללא מייל:**
   סורק את כל הפידים, מריץ סינון ובדיקת כתוביות ב-YouTube, ומדפיס טבלה של מה יסוכם כטקסט מול אודיו והערכת טוקנים:
   ```powershell
   python main.py --dry-run
   ```

3. **בדיקת פרק בודד מקצה לקצה ושליחת מייל ניסיון:**
   ```powershell
   python main.py --test-one
   ```

4. **הרצה רגילה:**
   ```powershell
   python main.py
   ```

---

## שלב 5: תזמון הרצה יומית אוטומטית ב-Windows (Task Scheduler)

1. פתחו את **Task Scheduler** (מתזמן המשימות) בחיפוש של Windows.
2. לחצו בצד ימין על **Create Basic Task...**
3. תנו שם למשימה (למשל `Daily Podcast Digest`) ובחרו **Daily** (יומי), למשל בשעה `07:30`.
4. בחרו **Start a program**:
   - **Program/script:** הנתיב המלא ל-Python בתוך ה-venv, לדוגמה:
     `C:\Users\dorde\PodcastSummery\.venv\Scripts\python.exe`
   - **Add arguments:**
     `main.py`
   - **Start in (חשוב!):** תיקיית הפרויקט:
     `C:\Users\dorde\PodcastSummery`
5. אשרו את היצירה. ניתן ללחוץ קליק ימני על המשימה ← **Run** כדי לבדוק שהיא רצה בהצלחה.
