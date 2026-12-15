# 🤖 Kripto Ajan

Hafızası olan, hatalarından ders çıkaran, haberleri takip eden ve **sanal parayla** kripto alım satımı yapan
yapay zekâ ajanı. Seninle Telegram'dan konuşur.

> Bu sürüm **gerçek para kullanmaz.** Fiyatlar gerçek (BtcTurk), bakiye ve işlemler sanaldır.

---

## Ne yapar?

Her 30 dakikada bir (ayarlanabilir) şu döngüyü çalıştırır:

```
 GÖR        → Fiyatlar, teknik göstergeler (RSI, trend, oynaklık), haberler, korku/açgözlülük endeksi
 HATIRLA    → Geçmiş işlemlerden çıkardığı dersler, senin talimatların, kendine aldığı notlar
 DÜŞÜN      → Yapay zekâ (Claude) hepsini okuyup karar verir ve gerekçesini yazar
 FREN       → Kodda sabit risk kuralları kararı kontrol eder (yapay zekâ bunları aşamaz)
 UYGULA     → Sanal alım/satım yapar, sana Telegram'dan bildirir
 DERS ÇIKAR → Kapanan her işlemden sonra "neyi doğru/yanlış yaptım" analizi yapar,
              yeni ders yazar, doğrulanan dersi güçlendirir, çürüyeni zayıflatır
```

Ayrıca:
- Her 5 dakikada stop-loss / kâr-al kontrolü yapar (yapay zekâ çağırmaz, ücretsiz).
- Her gece 23:00'te gün sonu raporu yazar, yarın için kendine not bırakır.
- Ders listesi 30'u geçince tekrar edenleri birleştirip sadeleştirir.

### Hafızası nasıl çalışıyor?
Tüm hafıza `veri/ajan.db` dosyasında durur. Ajanı kapatıp açsan da hiçbir şey unutulmaz.

| Hafıza | Örnek | Nereden gelir |
|---|---|---|
| **Dersler** | "RSI 70 üstündeyken haber kaynaklı alım yapma, 3 denemenin 2'si stopla kapandı" | Kapanan işlemlerin analizi |
| **Talimatlar** | "Hafta sonu işlem yapma" | Sen Telegram'dan söylersin |
| **Notlar** | "BTC 3.6M direnci kırarsa tekrar bak" | Ajan kendine bırakır (süreli) |
| **İşlem geçmişi** | Her alım/satım, gerekçesi ve o anki piyasa durumu | Otomatik |

---

## Kurulum (Windows)

### 1. Python kur
[python.org/downloads](https://www.python.org/downloads/) adresinden Python 3.12 veya üstünü indir.
Kurulumun ilk ekranında **"Add Python to PATH"** kutusunu mutlaka işaretle.

### 2. Projeyi kur
Zip'i bir klasöre çıkar, içindeki **`kurulum.bat`** dosyasına çift tıkla. Gerekli paketleri kurar ve `.env` dosyasını oluşturur.

### 3. Hiçbir anahtar olmadan dene
**`demo.bat`**'a çift tıkla. Sahte bir piyasada 1 haftalık simülasyonu birkaç saniyede çalıştırır.
Bu modda "deneme beyni" (basit kurallar) çalışır, yapay zekâ yoktur, ücret çıkmaz. Amaç, sistemin
çalıştığını görmek: alım, stop, kâr-al, ders çıkarma, gün sonu raporu.

### 4. Telegram botu oluştur
1. Telegram'da **@BotFather**'ı aç, `/newbot` yaz, bota bir isim ver.
2. Verdiği **token**'ı `.env` dosyasında `TELEGRAM_BOT_TOKEN=` satırına yapıştır.
3. Chat ID'yi şimdilik boş bırak (6. adımda öğreneceğiz).

### 5. Yapay zekâ anahtarı al
1. [console.anthropic.com](https://console.anthropic.com) adresinde hesap aç, biraz kredi yükle.
2. **API Keys** bölümünden anahtar oluştur, `.env`'de `ANTHROPIC_API_KEY=` satırına yapıştır.

Kullandıkça ücret çıkar. Maliyeti düşürmek için `CYCLE_MINUTES`'i artırabilir (örn. 60) ya da
`MODEL=claude-haiku-5-5` yapabilirsin.

### 6. Kontrol et ve başlat
1. **`kontrol.bat`**: borsa, haber, yapay zekâ ve Telegram bağlantılarını tek tek test eder.
2. **`baslat.bat`**: ajanı başlatır. Telegram'da botuna herhangi bir mesaj at; sana **chat ID**'ni söyler.
3. O numarayı `.env`'de `TELEGRAM_CHAT_ID=` satırına yaz, pencereyi kapatıp `baslat.bat`'ı tekrar aç.

Artık bot sana bildirim atar, sen de ona yazabilirsin. 🎉

> `.env` dosyasını Not Defteri ile açabilirsin. Bu dosyada şifrelerin var, kimseyle paylaşma.

---

## Telegram'da kullanım

| Komut | Ne yapar |
|---|---|
| `/durum` | Portföy, kâr/zarar, açık pozisyonlar |
| `/islemler` | Son işlemler ve başarı oranı |
| `/dersler` | Öğrendiği dersler (★ = önem) |
| `/talimatlar`, `/unut 3` | Talimatlarını gör / sil |
| `/notlar` | Kendine aldığı notlar |
| `/haberler` | Son haberler |
| `/takip`, `/ekle DOGE`, `/cikar DOGE` | Takip listesi |
| `/calistir` | Beklemeden şimdi analiz yap |
| `/rapor` | Gün sonu raporunu şimdi yaz |
| `/dur`, `/devam` | Yeni alımları durdur / başlat (stop'lar çalışmaya devam eder) |
| `/sifirla EVET` | Sanal parayı başa al (dersler ve talimatlar kalır) |

Komut dışında yazdığın her şey sohbettir:
- "BTC'yi neden sattın?"
- "Bundan sonra tek coine %15'ten fazla para koyma" → kalıcı talimat olarak kaydeder
- "Yarın FED faiz kararı var, dikkatli ol" → not olarak alır
- "DOGE'u da izle" → takip listesine ekler

---

## Risk freni

`.env` içindeki bu kurallar **koddadır**, yapay zekâ ne derse desin aşılamaz:

| Ayar | Varsayılan | Anlamı |
|---|---|---|
| `MAX_POSITION_PCT` | 25 | Tek coine en fazla varlığın %25'i |
| `MAX_TOTAL_EXPOSURE_PCT` | 80 | En az %20 her zaman nakit kalır |
| `MAX_DAILY_LOSS_PCT` | 5 | Gün içinde %5 zarar edilirse o gün yeni alım yok |
| `DEFAULT_STOP_LOSS_PCT` | 5 | Stop verilmezse %5 aşağıya stop konur |
| `MAX_STOP_LOSS_PCT` | 15 | Stop en fazla %15 uzakta olabilir |
| `MIN_CONFIDENCE` | 0.6 | Ajan bundan az eminse alım yapmaz |
| `MAX_TRADES_PER_DAY` | 10 | Günlük işlem sınırı |
| `LOSS_COOLDOWN_HOURS` | 6 | Stop olan coine 6 saat dokunulmaz |

---

## Diğer çalıştırma şekilleri

Terminalden (`kurulum.bat`'ın oluşturduğu `.venv` aktifken):

```
python -m ajan              # canlı (gerçek fiyat, sanal para)
python -m ajan --demo       # sahte piyasa simülasyonu (internet gerekmez)
python -m ajan --demo --saat 720            # 1 aylık simülasyon
python -m ajan --demo --claude --saat 48    # demoda gerçek yapay zekâ (ücret çıkar)
python -m ajan --tek        # tek analiz yapıp çık
python -m ajan --kontrol    # bağlantı testi
python -m ajan --performans # bot ne durumda, "tutsaydım" kıyası
python -m ajan --gecmis     # geçmiş 90 günle test (kaldığı yerden devam eder)
python -m pytest -q         # otomatik testler
```

## Buluta taşıma (7/24 çalışsın diye)

Proje Docker'a hazır. Bir sunucuda:

```
docker build -t kripto-ajan .
docker run -d --name ajan --restart always --env-file .env -v ajan-veri:/app/veri kripto-ajan
```

`-v ajan-veri:/app/veri` hafızanın kalıcı olmasını sağlar. Hafıza silinirse ajan her şeyi unutur, o yüzden bu kısmı atlama.

## Dosyalar

```
ajan/
  agent.py         ana döngü: gör → hatırla → düşün → uygula → ders çıkar
  brain.py         yapay zekâ beyni (Claude) + deneme beyni
  prompts.py       ajanın kişiliği ve talimatları (davranışını buradan değiştirebilirsin)
  memory.py        dersler, talimatlar, notlar, sohbet geçmişi
  portfolio.py     sanal portföy (komisyon ve kayma dahil)
  risk.py          risk freni
  market.py        fiyatlar ve teknik göstergeler
  news.py          haberler ve korku/açgözlülük endeksi
  telegram_bot.py  Telegram komutları ve sohbet
  db.py            hafıza veritabanı (SQLite)
tests/             internetsiz otomatik testler
```

## Sırada ne var?

- [ ] Geçmiş verilerle geriye dönük test (backtest): stratejiyi aylar öncesinin verisiyle sınamak
- [ ] Performans grafikleri (varlık eğrisi, başarı oranı)
- [ ] Daha fazla veri: 4 saatlik/günlük mumlar, Türkçe haber kaynakları
- [ ] Gerçek para modu: en son adım, uzun süre sanal başarıdan sonra
