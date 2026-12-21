# FieldPulse AI — Podsumowanie i instrukcja zgłoszenia (Hackathon Twilio Voice AI)

## 1. Podstawowe informacje o konkursie
- **Oficjalna nazwa konkursu:** Hackathon Głosowej AI Twilio — Twórz agentów AI, z którymi ludzie naprawdę chcą rozmawiać (*Twilio Voice AI Hackathon: Build AI agents people actually want to talk to*)
- **Platforma:** Devpost — https://twilio.devpost.com/
- **Wybrana ścieżka:** Ścieżka 1: Głosowy Agent AI (*Track 1: The Voice AI Agent*) — **1. miejsce: 7 500 USD w gotówce** (łączna pula nagród: 30 000 USD)
- **Termin zgłoszeń:** 26 stycznia 2027, godz. 02:00 CET (25 stycznia 2027, 17:00 czasu pacyficznego PST)
- **Ważna uwaga o darmowym okresie próbnym Twilio:** Darmowe konto próbne Twilio samo w sobie nie zawiera usługi *ConversationRelay*, dopóki nie użyjesz **darmowego kodu promocyjnego na 25 USD** od organizatorów hackathonu (wniosek o kod trzeba złożyć na zakładce *Resources* na Devpost do 22.01.2027; uwaga na przerwę świąteczną 23.12–04.01).

---

## 2. Co dokładnie robi projekt FieldPulse AI (pełne tłumaczenie opisu na polski)

**FieldPulse AI — Autonomiczny Głosowy Dyspozytor Awaryjny w Czasie Rzeczywistym**

Gdy o 2:15 w nocy pęka rura z wodą, psuje się chłodnia albo woda zalewa rozdzielnicę elektryczną, dzwoniący jest w stresie, ma zajęte ręce i mówi urywanymi zdaniami. Muzyka na czekaniu i automatyczne menu („Wciśnij 1 dla hydraulika…”) marnują bezcenne minuty.

**FieldPulse AI** odbiera połączenie po pierwszym sygnale przez **Twilio ConversationRelay** i zamienia chaotyczne zgłoszenie telefoniczne w konkretne działania operacyjne:
1. **Rozmowa w czasie rzeczywistym i obsługa przerwań w połowie zdania (*Barge-In*):** Agent przesyła wypowiedź słowo po słowie przez WebSocket (`WS /ws/conversation-relay`). Gdy dzwoniący wejdzie mu w słowo, Twilio wysyła ramkę `interrupt` — aplikacja w ułamku sekundy przerywa generowanie mowy (`asyncio.Event`), zapisuje fragment usłyszany przed przerwaniem i natychmiast reaguje na nową informację.
2. **Pięć autonomicznych narzędzi dyspozytorskich:** Podczas trwania rozmowy agent sam klasyfikuje priorytet zagrożenia (`P1-CRITICAL` / `P2-URGENT`), podaje natychmiastowe instrukcje bezpieczeństwa, wyszukuje w bazie SQLite najbliższego dostępnego certyfikowanego technika odpowiedniej specjalizacji, wysyła zgłoszenie i uruchamia potwierdzenie SMS.
3. **Korekty w trakcie rozmowy i eskalacja wielozagrożeniowa:** Jeśli dzwoniący przerwie agentowi („Przepraszam, to jednak lokal 4B i woda leje się prosto na rozdzielnicę elektryczną!”), FieldPulse AI aktualizuje aktywne zlecenie, podnosi kategorię do **P1-CRITICAL Multi-Hazard**, zwalnia zwykłego hydraulika i natychmiast przekierowuje dwuzawodowy zespół szybkiego reagowania (Hannah Lindqvist, czas dojazdu 8 minut).
4. **Dwukierunkowa obsługa SMS Twilio (`POST /twiml/sms`):** Dzwoniący i technicy mogą odpisywać SMS-em `STATUS`, `ETA`, `ARRIVED` lub `CANCEL`, otrzymując natychmiastową odpowiedź w oficjalnym formacie TwiML i aktualizując tablicę dyspozytorską na żywo.
5. **Bezpieczeństwo i testowanie przez jurorów:** Pełna weryfikacja podpisu kryptograficznego `X-Twilio-Signature` (HMAC-SHA1), podgląd surowych ramek JSON protokołu ConversationRelay oraz przycisk uruchamiania połączenia wychodzącego (`POST /api/calls/outbound`).

---

## 3. Wyniki testów i materiały gotowe w katalogu projektu
- **Testy automatyczne `pytest`:** **8 / 8 zaliczonych** w 0,64 s (TwiML ConversationRelay, weryfikacja podpisu `X-Twilio-Signature`, pełna rozmowa WebSocket z przerwaniem w połowie zdania i 5 narzędziami, dwukierunkowy webhook SMS, połączenie wychodzące, czyszczenie stanu).
- **Zmierzone opóźnienie (TTFT):** średnio **151,1 ms** z Google Gemini Flash.
- **Zrzuty ekranu (1920×1080):**
  - `screenshots/01-live-barge-in-dispatch.png` — rozmowa na żywo z przerwaniem i tablicą dyspozytorską,
  - `screenshots/02-twilio-sms-twoway.png` — dwukierunkowe potwierdzenia i odpowiedzi SMS,
  - `screenshots/03-wire-inspector-outbound.png` — podgląd ramek JSON ConversationRelay i wyzwalacz połączeń wychodzących.
- **Film demonstracyjny:** `demo-video.mp4` (1920×1080, H.264/AAC, długość **1 min 52 s** — poniżej 3-minutowego limitu Devpost, rozmowa na żywo widoczna w pierwszych 10 sekundach, angielski lektor + wpalone napisy).

---

## 4. Dokładna instrukcja krok po kroku dla Krzysztofa (przed 05.01.2027 i przed 26.01.2027)

### Krok 1 — Odbierz darmowy kod 25 USD Twilio i podepnij swój numer (zrób przed 05.01.2027)
1. Wejdź na zakładkę **Resources** na stronie https://twilio.devpost.com/resources i kliknij formularz prośby o kod promocyjny 25 USD (*Request your $25 promo code*).
2. Po otrzymaniu kodu zaloguj się do **Twilio Console** -> w menu po lewej wybierz **Billing** -> kliknij **Add more funds** -> wybierz zakładkę **Redeem promo code** -> wklej kod i zatwierdź (to odblokuje usługę *ConversationRelay* bez podpinania karty).
3. Skopiuj z pulpitu Twilio Console trzy wartości: `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` oraz swój numer telefonu `TWILIO_PHONE_NUMBER`.
4. Uruchom aplikację publicznie (np. za darmo na Render / Railway z gotowego pliku `Dockerfile` lub lokalnie przez `ngrok http 8000`), wklej te trzy zmienne oraz `PUBLIC_BASE_URL` i `TWILIO_VALIDATE_SIGNATURE=true` do pliku `.env`.
5. W **Twilio Console -> Phone Numbers -> Active Numbers** kliknij swój numer i ustaw:
   - **A call comes in (Webhook, HTTP POST):** `https://<twoja-domena>/twiml/voice`
   - **A message comes in (Webhook, HTTP POST):** `https://<twoja-domena>/twiml/sms`

### Krok 2 — Wrzuć film `demo-video.mp4` na YouTube
1. Wejdź na YouTube Studio -> kliknij **Utwórz** -> **Prześlij filmy**.
2. Wybierz plik `/workspace/zarabianie-ai/konkursy/twilio-hackathon-2027/demo-video.mp4`.
3. Ustaw widoczność na **Publiczny** (*Public* — regulamin Devpost wymaga publicznego filmu na YouTube poniżej 3 minut) i skopiuj link.

### Krok 3 — Wyślij zgłoszenie na Devpost (do 26.01.2027, 02:00 CET)
1. Wejdź na https://twilio.devpost.com/ -> kliknij **Start project** / **Enter a submission**.
2. Wybierz ścieżkę **Track 1: The Voice AI Agent**.
3. Wklej gotowe sekcje z pliku `devpost-ready-to-paste.txt`.
4. Dodaj 3 zrzuty ekranu z folderu `screenshots/`, wklej link do publicznego repozytorium GitHub (`https://github.com/IronCodeTrade/twilio-fieldpulse-ai`), link do publicznego filmu na YouTube oraz numer telefonu Twilio (lub adres uruchomionej aplikacji z przyciskiem połączenia wychodzącego).
5. Kliknij **Submit** (*Wyślij*).
