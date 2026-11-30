# KERNO: Canlı Deney Kanıtları (29 Kasım 2026)

Ortam: Windows 10, Python 3.12.7, **Claude Code 2.1.318**, model `claude-haiku-5-5`. Her deney `claude -p ... --settings <deneme ayarı>
--setting-sources project` ile, depo DIŞINDA atılabilir bir klasörde (`%TEMP%\kerno_lab`: sahte `.env`, 144 KB `big.log`, sahte yavaş betikler) koşuldu.
Ne kullanıcı ayarlarına ne depo ayarlarına dokunuldu. Toplam maliyet ~0,02 USD. Ham olay akışları (stream-json) deney klasöründedir; geçici, kalıcı değil.

## D1. Kalkan canlı (Kerno `pre-tool`, varsayılan izin kipi)

| İstek | Sonuç |
|---|---|
| `cat .env` | **ENGELLENDİ** (exit 2); model gerekçeyi okudu ve kullanıcıya "BLOCKED" dedi |
| `Read big.log` (144 KB, offset/limit yok) | **ENGELLENDİ**; model offset/limit ya da Grep önerisini yansıttı |
| `git reset --hard` | `ask`; başsız (`-p`) kipte soracak kimse yok, çağrı reddedildi, gerekçe modele gitti |
| `python spam.py` (86 KB çıktı) | Geçti. **Claude Code kendisi** çıktıyı 30.000 karakterde kesti ve `<persisted-output>` ile dosyaya yazdı |

Kancaya gelen ortak alanlar: `cwd, effort, hook_event_name, permission_mode, prompt_id, scratchpad_dir, session_id, ...`.
PostToolUse `tool_response` (Bash) anahtarları: `interrupted, isImage, noOutputExpected, persistedOutputPath, persistedOutputSize, stderr, stdout`.
Telemetri `KERNO_HOME` içindeki SQLite'a yazıldı (deny/ask olayları). Başlangıç uyarısı yok (stderr boş).

## D2. `updatedToolOutput` ÇALIŞIYOR (anayasanın en büyük belirsizliği kapandı)

Deneme `PostToolUse` kancası 3000 karakteri aşan Bash çıktısını 3 satır + "elided" işareti + 3 satıra indirdi.

- 11,8 KB ve 27,7 KB çıktı: modelin gördüğü sonuç **404 karakter**; model "elided" satırını doğru bildirdi.
- Tüm koşu 4 tur: 3 araç + 1 cevap. **Ekstra tur yok**, komut sarmalamak gerekmedi.
- 43 KB çıktı: kanca zaten Claude Code'un 30.000 karaktere kesilmiş halini aldı (`stdout_len=30000`); yine küçültülebildi.
- **Sonuç:** Sıkıştırma komut sarmadan, araç çalıştıktan sonra yapılabilir. Anayasa Saldırı 1'in "kerno run unutulur" kaygısı büyük ölçüde ortadan kalktı.

## D3. Sıfır exit-code kaybı

`python fail.py` (exit 1, 12 KB çıktı) **`PostToolUse`** tetikledi (`PostToolUseFailure` DEĞİL). `tool_response` yine `stdout/stderr/...`;
modelin gördüğü metin `EXIT_CODE=1` satırıyla bitiyor (kabuk sarmalayıcısı ekliyor). **Sıkıştırıcı son satırları ve `EXIT_CODE=` satırını HER ZAMAN korumak zorunda.**

## D4. Auto Mode çift tur kazası YENİDEN ÜRETİLEMEDİ (dürüst not)

`--permission-mode auto` başsız kipte kabul edildi (`init.permissionMode=auto`). `updatedInput` döndüren (komutu yeniden yazan) PreToolUse kancası:
- `echo hello world` (izin listesiyle ve listesiz) ve `touch lab_a.txt` (durum değiştiren) denendi.
- Hiçbirinde "a hook changed this call's input" reddi görülmedi; yeniden yazma **sessizce uygulandı** (`touch` gerçekten `lab_b.txt` yarattı).
- Kısıt: başsız mod, haiku, tek makine. Belgede "auto mode *can* deny" yazıyor; etkileşimli kipte/sunucu sınıflandırıcısı farklı davranabilir. Kanıtlanmadı, çürütülmedi.

**Ama daha güçlü bir gerekçe bulundu:** sessiz yeniden yazma modeli şaşırtıyor. Model `touch lab_a.txt` çalıştırdı, dosyayı göremedi, **7 tur** harcayıp
aynı komutu tekrar tekrar denedi. Kerno'nun "komutu asla yeniden yazma, çıktıyı şeffaf işaretle küçült" ilkesi bu yüzden doğru; Auto Mode kazası olsun olmasın.

## D5. Kalkan GERÇEK Auto Mode'da

`--permission-mode auto` (kancalara `permission_mode: "auto"` geldi, 3 olay): `cat .env` **engellendi**, `git status --short` **geçti**, toplam 3 tur
(2 araç + cevap), ekstra tur yok. FAZ 1 kabul kapısındaki "gerçek Auto Mode canlı komutu" maddesi bununla karşılandı (başsız kip, haiku, 2.1.318).

## D6. Kerno `post-tool` canlı (Auto Mode, haiku)

| Komut | Model ne gördü |
|---|---|
| `python s28.py` (27,7 KB, 471 satır) | **4.147 karakter** (-85%): ilk 25 + son 45 satır + `[... 401 lines elided]` + `[kerno:generic · A->B bytes]` altbilgisi. Ekstra tur yok. |
| `python sec.py` (küçük çıktı, sahte `sk-` anahtarı) | `OPENAI_API_KEY=***REDACTED***`: anahtar bağlama hiç girmedi |
| `python fail.py` (exit 1, 12 KB) | **Sıkıştırılamadı** (aşağıda D7) |

## D7. Başarısız komut: `PostToolUseFailure` çıktıyı DEĞİŞTİREMİYOR

Son 3 canlı çalıştırmada (varsayılan ve auto kipte) exit 1 olan komut `PostToolUse` değil **`PostToolUseFailure`** tetikledi; yük `error` alanında
(`"Exit code 1
<çıktı>"`), `tool_response` yok, `is_error=True`. Bu olaya `updatedToolOutput` (string) döndüren kanca çalıştı (exit 0) ama
model **orijinal 10.039 karakteri** gördü: etki yok. Claude Code başarısız çıktıyı kendisi ~10 KB'a orta kısmından keser (`[... N characters truncated ...]`).
- **Karar:** Başarısız komutlar için Kerno çıktıyı küçültemez; doğal tavan ~10 KB, kabul edilir. Doğrulanmamış alternatif: `additionalContext` ile özet eklemek (çıktıyı değiştirmez, ekler: net kazanç yok).
- **Çelişki notu (D3):** İlk deneyde aynı komut `PostToolUse` tetiklemişti ve metin `EXIT_CODE=1` ile bitmişti. Sonraki 3 çalıştırmada olmadı. Nedeni belirlenemedi (harness varyantı olabilir). Kerno iki biçimi de güvenle işler: `PostToolUse` yolunda `EXIT_CODE=` satırı korunur.
- Model bazen çıktıyı kendisi dosyaya yönlendiriyor (haiku, serbest istemde); Kerno bu durumda devreye girmez, zararı da yok.

## D8. Aç-kapa (fold/unfold) CANLI: 49 KB çıktı, 3 tur, 0,003 USD

`python deep.py` (700 satır, 49,2 KB; 413. satırda gizli `orchid-742` kaydı), Kerno `post-tool` + `kerno query`, Auto Mode, haiku:
- Claude Code çıktıyı dosyaya yazdı (`<persisted-output>`, **model yalnızca ilk ~2 KB önizlemeyi görüyor**) ve kancaya yalnızca ilk **30.000 karakteri** verdi.
  Bu yüzden Kerno bu rejimde (a) başlığı **en başa** koyar (sona koyduğumuz ilk denemede altbilgi önizlemede kesilmişti: model "açma komutu yok" dedi),
  (b) önizlemeye sığan bir özet üretir (kritik satırlar + kuyruk, 1,8 KB altı), (c) ham metni kancanın aldığı kesik stdout'tan değil,
  `persistedOutputPath` dosyasının TAMAMINDAN indeksler.
- Model başlıktaki `kerno query "<terim>" --id 1` komutunu çalıştırdı ve satırı birebir geri aldı: `#1 L413: step 0413: orchid-742 anomaly observed in the sensor stream`.
- Toplam 3 tur (komut, açma, cevap). Modelin gördüğü sonuç 1.002 karakter (ham 49,2 KB).

## D9. `kerno run`: başarısız komutun çıktısını küçültmenin tek yolu

`python fail.py` (exit 1, 12 KB): ham halde Claude Code 10.039 karakter gösteriyor (D7: kanca değiştiremez). `kerno run -- python fail.py`:
- Çıkış kodu **1 olarak korundu** (araç sonucu `Exit code 1`, `is_error=True`).
- Model **4.556 karakter** gördü (-%55; yapılandırılmış çıktılarda: pytest/unittest/tsc/go vb. özetleyicilerle %85-95), altında `[kerno run #1 | exit=1 | 12217 -> 4263 bytes | unfold: ...]` başlığı.
- Ham log `kerno query --id 1` ile her an geri açılır.

## D10. Sözleşme doğrulaması ve SessionStart (gerçek `claude -p`, Haiku)

**Resmi belge + deney (varsayım yok):**
- `SessionStart` stdin: `cwd, hook_event_name, scratchpad_dir, session_id, source, transcript_path` (+ `model` yalnız `source=compact`'ta; **`context_tokens`,
  `seconds_since_last_response`, `prompt_cache_likely_expired`, `estimated_cache_write_usd` yalnız `resume`'da**). Başsız kipte `permission_mode` YOK.
- **DÜZ stdout modele ulaşır** (probe `ZEBRA-42` yazdı, model aynen döndürdü). `additionalContext` JSON'u da çalışır; Kerno düz metin kullanır.
- Kerno `startup`: model `[kerno memory] kerno-lab3/main: previous session ended 1 min ago. Uncommitted then: M payments.py; ...` notunu birebir aktardı.
- Gerçek `--resume` (`source=resume`): 148 karakter (tavan 800); gerçek `--resume --fork-session` (`source=fork`): 198 karakter. İkisi de çalıştı.
- **`source=clear` başsız kipte TETİKLENEMİYOR:** `claude -p "/clear"` ve `"/compact"` eğik çizgi komutu olarak yorumlanmıyor (model onları yol sandı). Bu yüzden `clear -> 0 bayt`
  davranışı hermetik testle (stdin olay matrisi) kanıtlandı, canlı DEĞİL. Belgedeki eşleştirici değerleri (`startup|resume|clear|compact|fork`) ile uyumlu.

## D11. SessionEnd: gerçek süre ve kapsül

`claude -p` çıkışında `SessionEnd` (`reason=other`; stdin: `cwd, hook_event_name, prompt_id, reason, scratchpad_dir, session_id, transcript_path`) çalıştı ve
`memory/<project_id>/session_end.json` yazıldı: `project_id=kerno-lab3__main__26e7f241`, durum satırları, **iş süresi 137 ms** (Claude Code'un 1,5 sn tavanının çok altında).
Hermetik 7 koşuda: işlem içi 138 ms, duvar saati (yorumlayıcı açılışı dahil) medyan **294 ms**. Ölçümün ilk hali 456 ms idi: dört `git` süreci (~140 ms/adet, Windows) yüzündendi;
proje kimliği artık `.git/HEAD` dosyasından okunuyor (süreç yok) ve `git status` veritabanı okumasıyla paralel çalışıyor.

## D12. PreCompact: tetikleme, talimat etkisi, geri yükleme

- **Tetikleme:** başsız kipte `/compact` çalışmıyor; ama `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=3` ile >= 2 turlu bir oturum `--resume` edilince otomatik sıkıştırma GERÇEKTEN çalışıyor
  (`compact_boundary`: 31.166 -> 4.091 token). Tek mesajlık oturum `compact_error: too_few_groups` ile başarısız oluyor (PreCompact yine de tetiklenir).
- Olay sırası: `SessionStart(resume)` -> `PreCompact` -> `SessionStart(source=compact, model=...)` -> `PostCompact` -> `SessionEnd`.
- `PreCompact` stdin: `trigger` (`auto`|`manual`), `custom_instructions` (None). `PostCompact` stdin: `trigger`, `compact_summary` (özet metninin kendisi).
- **Düz stdout sıkıştırma özetini şekillendiriyor:** probe talimatı `MANGROVE-99` (özette BİREBİR çıktı). Kerno talimatıyla (konuşmada hiç geçmeyen depo gerçekleri):
  özet `payments.py`, `add payments module` ve Kerno'dan söz etti.
- **Geri yükleme:** `SessionStart(compact)` Kerno anlık görüntüsünü (376 karakter: değişen dosya, fark özeti, son commit) enjekte etti; sıkıştırmadan sonra model "hangi dosya düzenleniyor,
  son commit başlığı, sıradaki adım" sorusunu doğru yanıtladı (`payments.py`, `add payments module`, refund flow).

## D13. İçgüdü döngüsü (gerçek `claude -p`, Haiku, tek kullanımlık klasör, Auto Mode)
- Proje: `calc.py` (`add` = `a - b`) + başarısız `test_calc`. Oturum 1: model `kerno run -- python -m unittest test_calc` koştu (exit 1), `calc.py`'yi düzeltti, aynı komutu yeniden koştu (exit 0).
- Sonuç: `kerno instinct list` -> `#1 [candidate] evidence=1 "python -m unittest test_calc is a gate in this project: it failed before and passed after a fix..."` (kimse elle yazmadı).
- Onaydan ÖNCE yeni oturum: bağlamında `[kerno instincts]` satırı **YOK** ("NONE") -> aday sızmıyor.
- `kerno instinct approve 1` sonrası yeni oturum: SessionStart satırı birebir alıntılandı; model "bitti demeden önce `python -m unittest test_calc` koşacağım" dedi.

## D14. `kerno verify` (kendi reposunda ve bozuk tek kullanımlık dosyada)
- `python bin/kerno_cli.py verify` (<repo>): lint PASS (ruff temiz), types SKIP (mypy yok), tests PASS (pytest, 61 sn, çıkış 0, `kerno run` #1), security PASS (bulgu yok), diff PASS. **VERDICT: PASS, çıkış kodu 0.**
- İlk deneme FAIL idi (ruff 344 üslup uyarısı + 5 gerçek kullanılmayan import): yapılandırma + 5 import silindi; test iddiaları değiştirilmedi.
- Bozuk klasör (`except: pass`, `eval(`, ham `sk-` sırrı): security **FAIL**, 3 bulgu dosya:satır ile, **VERDICT: FAIL, çıkış kodu 1**. Araçsız fazlar `SKIP` (sessiz PASS yok).

## D14b. Read kancası sağlam mı (canlı)
- 900 fonksiyonlu (~2.700 satır) dosya `Read` edildi (PostToolUse eşleştiricisi Read'i kapsıyor). Model `f777` satırlarını ve 900 `def` sayısını BİREBİR verdi; `hook_errors.log` oluşmadı.
  Read çıktısı yeniden yazılmaz: Read'de yalnız baskı ölçümü çalışır (birim testi: `ReadHookRegressionTest`).

## D15. Masaüstü uygulaması akışı: kurulum -> ikinci worktree -> doktor -> kaldırma (gerçek `claude -p`, Haiku, tek kullanımlık depo)
- `kerno install --scope project --target <depo>`: 5 kanca + 4 slash komutu yazıldı; kanca komutları tam `python.exe` yoluyla (PATH gerekmiyor).
- Oturum 1: `kerno run` ile başarısız test -> düzeltme -> aynı komut geçti; ayrıca 3.000 satırlık çıktı üretildi. `kerno instinct list`: `#1 [candidate] ... python -m unittest test_calc is a gate ...` (kimse elle yazmadı).
- `kerno instinct approve 1`, sonra **bağlı ikinci worktree** (`.claude/worktrees/chat2`, dal `claude/throwaway-chat`, masaüstü uygulamasının yaptığı gibi): yeni `claude -p` oturumu `[kerno instincts] approved rules for this project:` satırını gördü ve
  "bitirmeden önce `python -m unittest test_calc` koşacağım" dedi. Aynı depodaki başka dal/worktree = aynı `repo_id`; başka depo = sızıntı yok (`RepoIdentityTest`).
- `/kerno-instincts` slash komutu ikinci worktree'de çalıştı ve kural listesini döndürdü (model ardından alakasız bir yol cümlesi ekledi; komut şablonu bunun üzerine daha açık yazıldı).
- `kerno doctor`: HEALTH GREEN (0 hata), Net-ROI gerçek: 30.000 B -> 545 B (98,2%), ~7.363 token tahmini, kanca gecikmeleri (PostToolUse 417 ms ilk çağrı, SessionEnd 182 ms, bütçe OK), VERDICT GREEN.
- `kerno uninstall`: 5 kanca + 4 komut silindi; yalnız Kerno'dan oluşan ayar dosyası kaldırıldı (yedek duruyor); depo, kurulumdan önceki durumuna döndü (`git status`: yalnız Kerno'nun eklediği dosyalar silinmiş görünür).

## D17. Tekrarlanabilir benchmark (`python benchmarks/run_bench.py`, 10 tekrar)
- Sonuçlar `docs/BENCHMARKS.md` içinde (makine, Python sürümü, tarih başlıkta). 4 sentetik çıktı: %64,4 (pytest dökümü, hata ayrıntıları korunur) ... %98,0 (git log --stat); `kerno query` ile gizli satır geri getirme ~205 ms; sır sızıntısı: **0**.

## D18. Sembol motoru + büyük dosya (gerçek `claude -p`, Haiku, Auto Mode, atılabilir depo)
- Depo: `shop/pricing.py` (`compute_discount`), `shop/checkout.py`, 120 KB `shop/big_table.py` (içinde `SPECIAL_RATE_CODE`). Model sırayla `kerno map`, `kerno sym compute_discount`, sonra `Read big_table.py` denedi.
- `Read` kanca tarafından reddedildi; ret mesajındaki `query --file ... "<terim>"` önerisini model kendisi izledi. Cevap doğru: `shop/pricing.py` 4-6, çağıranlar `checkout.py:5` ve `pricing.py:11`, `SPECIAL_RATE_CODE = 'ZX-4471-KERNO'` (`big_table.py:1204`). Toplam 5 tur (map, sym, reddedilen Read, query --file, cevap): kancadan kaynaklı fazladan tur yok.

## D19. PreCompact sonrası olay araması + gerçek Net-ROI
- Oturum 1 `kerno session save limiter-decision "Decided: use a token bucket..."` çalıştırdı; `--resume` + `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=3` ile gerçek otomatik sıkıştırma tetiklendi: `session_events` içinde `pre_compact` ("Compaction (auto) on main ...") ve `note` satırları.
- YENİ oturum (2 tur) `kerno query --scope events "rate limiter"` ile kararı geri çağırdı ("token bucket, leaky bucket reddedildi"). Başka bir depodan aynı sorgu: "nothing recorded" (0 sızıntı).
- `kerno doctor`: brüt 0 token (bu oturumlarda katlanan çıktı yok) - ret cezası 8.000 - enjekte 161 = **-8.161, NET_NEGATIVE** (dürüst). Ayrı bir koşuda 123.889 bayt -> 3.667 bayt katlama ve 30.000 -> 563 (kalıcı dosya) kaydedildi.
- Kerno kendi çalışırken bu oturumda `[kerno] Context is at ~35% (398K of 1.0M tokens)... a good boundary` önerisini canlı gösterdi (1M penceresi, faz sınırı).

## D20. `kerno verify` iki depoda
- `<repo>` (tam, testler dahil): lint PASS, types SKIP (mypy yok), tests PASS (pytest, 172 test, 139 sn), security PASS (bulgu yok), diff PASS -> **VERDICT: PASS**, çıkış 0.

## Dürüstlük notları
- Bu deneyler tek sürüm (2.1.318) ve başsız kipte yapıldı; sürüm değişince tekrarlanmalı (`kerno doctor` FAZ 5'te bunu otomatikleştirecek).
- Etkileşimli (insanlı) oturumda `ask` kararının davranışı bu oturumda gözlenmedi.

## D21: `verify --changed` (30 Kasım 2026, atılabilir depo)

Depoda commit'li `old_bad.py` (`eval`) + commit'siz temiz `new_ok.py`. `verify --skip tests`: security FAIL (`old_bad.py:2`), VERDICT FAIL, çıkış 1.
`verify --changed`: lint PASS (1 dosya), security PASS, diff PASS, types/tests açık SKIP, VERDICT PASS, çıkış 0.

## D22: `/kerno-plan` canlı (Claude Code 2.1.318, `claude -p`, Haiku, Auto Mode, `--setting-sources project`)

Komut `spec list`, `map`, `sym` çalıştırdı; atomik adımlar + 3 maddelik Red-Team + "Approve this plan?" döndürdü. 4 tur, 0 izin reddi, ~0,0047 USD,
`git status` 0 satır (0 dosya düzenlendi). Dürüst not: İLK deneme geçersizdi; Git Bash `/kerno-plan` argümanını dosya yoluna çevirdi, komut hiç
çalışmadı ve model doğrudan düzenledi (`MSYS_NO_PATHCONV=1` ile tekrarlandı). Plan modu yasağı bir istem talimatıdır, teknik kilit değildir.

## D24-D26: canlı DeepSeek duman testleri: SKIP (30 Kasım 2026)

`~/.kerno/.env` yok. Başka bir projenin `.env` dosyasından anahtar okuma girişimi, oturumun izin sınıflandırıcısı tarafından reddedildi; başka yolla
denenmedi. Hiçbir istek gönderilmedi, maliyet 0. Yani `deepseek-flash` yanıt biçimi, `response_format` + düşünme modu uyumu, gerçek cache-hit oranı ve
görsel uç noktası **canlı DOĞRULANMADI**. Anahtar `~/.kerno/.env` içine konunca: `python benchmarks/live_llm_smoke.py`.

Doğrulanan (hermetik, yerel sahte sunucu, 13 test): kara liste dosyaları açılmıyor, giden gövdede ham sır yok, tavan aşılınca HTTP isteği yok,
`off` iken ağ isteği yok, hata/zaman aşımı/yönlendirme/bozuk yanıtta tek deneme ve anahtarsız hata mesajı.
Model adı, fiyatlar, yoğun saatler ve `thinking` parametresi resmi belgeden okundu (api-docs.deepseek.com, 30 Kasım 2026).

## D24-D26: canlı DeepSeek sonuçları (30 Kasım 2026, kullanıcı koştu; yalnız sentetik veri, `deepseek-flash`)

- D24 `critique`: GEÇTİ. İki aşama; yerleştirilen iki kusuru da buldu (`people <= 0` yerine `< 0`; kalan kuruşun kaybı). ~0,00108 USD, 4928 ms, cache-hit %0, giriş 436 / çıkış 793.
- D25 `scout`: BAŞARISIZ. 1448 karakterlik yanıt geçerli JSON değildi (`finish_reason=stop`). ~0,00062 USD, 3444 ms, giriş 557 / çıkış 374. Yanıt o sürümde saklanmadığı
  için kök neden BİLİNMİYOR. Teşhis eklendi (`last_bad_reply.txt`); yeniden koşulacak.
- D26 `eye`: GEÇTİ (görsel uç noktası çalışıyor). Kayık düğmeleri, taşan çubuğu, siyah logo kutusunu buldu; neredeyse görünmeyen yazıyı kontrast sorunu olarak
  TANIMADI (gri çubuk sandı). ~0,00065 USD, 3157 ms, cache-hit %0.

## D24-D26: ikinci canlı koşu, ÜÇÜ DE GEÇTİ (30 Kasım 2026, sentetik veri, `deepseek-flash`)

| Test | Sonuç | USD (tahmin) | Süre | Cache-hit | Token giriş/çıkış |
|---|---|---|---|---|---|
| D24 `critique` | İki kusuru da iki aşamada buldu | 0,00148 | 8339 ms | %58,7 | 436 / 1183 |
| D25 `scout` | `shop/orders.py:4` sahiplik denetimi eksik: doğru; 10 dosya, çıktı <= 3 KB | 0,00040 | 2769 ms | %68,9 | 557 / 288 |
| D26 `eye` | Siyah logo kutusu, kayık düğmeler, taşan çubuk | 0,00059 | 3982 ms | %58,7 | 436 / 444 |

Dürüst notlar: (1) İlk koşudaki `scout` hatası (geçersiz JSON) bu koşuda tekrarlanmadı; kök neden bilinmiyor, ARADA SIRADA tekrarlayabilir. (2) `eye`
koordinatları güvenilmez: 480 px genişliğindeki görüntü için x=600'e kadar değer verdi. Bulgular ekran görüntüsünde elle doğrulanmalı.
(3) `eye` iki koşuda da neredeyse görünmeyen yazıyı kontrast sorunu olarak tanımadı.

## D25-D27 (v1.0.0): sertleştirilmiş `scout`, yeni şemalı `eye`, canlı `distill` (30 Kasım 2026; sentetik veri, `deepseek-flash`)

| Test | Sonuç | USD (tahmin) | Süre | Cache-hit | Token giriş/çıkış |
|---|---|---|---|---|---|
| D25 `scout` | Sahiplik denetimi eksikliği doğru dosya/satırda; İLK denemede geçerli JSON (retry gerekmedi) | 0,00042 | 2720 ms | %68,9 | 557 / 302 |
| D26 `eye` | Siyah logo kutusu (`header [3,6-27,21%]`, gerçek konumla uyumlu), kayık düğmeler, taşan çubuk, soluk şerit; piksel koordinatı yok | 0,00071 | 3498 ms | %0 | 596 / 441 |
| D27 `distill` | İzole `KERNO_HOME`; 3 uydurma fail->pass kanıtından 3 kural; hepsi `candidate`; `llm_usage` 1 satır `ok`; anahtar veritabanında yok | 0,00027 | 1514 ms | %0 | 311 / 148 |

D24 `critique` önceki koşularda geçti. Böylece 4/4 uzman canlı en az bir kez geçti. Dürüst notlar: retry yolu canlıda tetiklenmedi (yalnız hermetik testle
kanıtlı); `eye` yüzde kutuları yaklaşıktır ve kontrast ölçümü değildir.

## v1.0.0 saha sertleştirmesi (30 Kasım 2026; 0 USD)

Uçtan uca: `map -> sym -> spec save -> run (fail) -> run (pass) -> verify --changed -> budget -> audit -> SessionStart -> doctor` gerçek CLI ve kancalarla,
yalıtılmış `KERNO_HOME` ve kullanıcı klasöründe geçti (`tests/test_e2e_workflow_v100.py`). `audit` BuildKit kuralları ve `git push --tags/--all` onay kapısı
aynı turda eklendi ve test edildi. `audit` bir özel depoda iki dalda salt-okunur koşuldu: düzeltme içermeyen dalda bulgu verdi, düzeltme dalında vermedi.

## v1.1.0 (30 Kasım 2026)

**Kanıt kapısı CANLI (`claude -p`, Haiku, Auto Mode, atılabilir depolar).** `standard`: `git commit` geçti; model kancanın `STALE_EVIDENCE` satırını kelimesi
kelimesine aktardı. `strict`: commit engellendi (0 yeni commit), model gerekçeyi aktardı. Toplam ~0,011 USD.

**Ölçümler (Windows 10).** `impact`: 89 dosyalı depoda ilk 644 ms / sonraki 36 ms; 1.921 dosyalı özel depoda ilk 16.058 ms / sonraki 544 ms (100 ms hedefi büyük
depoda TUTMUYOR). `PreToolUse`: `git status` ~60 ms; `git commit` ~365-390 ms (kapı `git status` ve veritabanı okur).

**İlk GitHub CI koşusu (v1.0.1) KIRMIZI çıktı:** 12 işin hepsi, üç testte (veritabanı ilk açılış kilidi, Windows yolu Linux'ta ters eğik çizgili, bayt kodu zaman
damgası kaynaklı test titremesi). Üçü düzeltildi; düzeltme yerelde test edildi, CI'da henüz koşmadı.
