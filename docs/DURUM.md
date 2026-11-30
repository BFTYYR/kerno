# KERNO: Durum, Doğrulanan Gerçekler, Anayasa Düzeltmeleri (29 Kasım 2026)

Bu dosya `KERNO_Master_Mimari_ve_Uygulama_Anayasasi.md` (ilk taslak; yalnız yerelde, depoya dahil değil) ile birlikte okunur. Anayasa vizyondur; bu dosya
**kodla ve resmi belgeyle doğrulanmış** durumdur. Çelişkide bu dosya kazanır. Her faz bitince burası güncellenir.

## 1. Şu an ne var (FAZ 1 TAMAM: kod + test + canlı doğrulama, bkz. KANITLAR.md)

| Parça | Dosya | Durum |
|---|---|---|
| Çapraz platform atomik yazım (WinError 5/32/33 yeniden deneme) | `platform_io.py` | 200 paralel yazım, 0 hata, yırtık dosya yok (test, Windows) |
| SQLite WAL + sürümlü migrasyon + telemetri | `db.py` | 8 süreç aynı anda ilk açılış, 0 `locked` (test) |
| Sır redaksiyonu (14 desen) | `shield/redactor.py` | önceki bir araçtan taşındı + testler |
| PreToolUse kalkanı (deny/ask iki kademe, Read boyut kalkanı) | `shield/guard.py`, `hooks/pre_tool.py` | 43 testin parçası |
| Tek-süreç dağıtıcı, fail-open + iz bırakma | `hooks/dispatcher.py` | `hook_errors.log` izi testli |
| Sıfır `re`/`json` yükü olan hızlı yol | `fastjson.py`, guard ön-filtre | Ölçüldü (aşağıda) |
| Katı hooks doğrulayıcı + JSON şema | `hookconfig.py`, `schemas/` | Python sabitleri ile şema dosyası birbirine kilitli (test) |

**Henüz YOK (uydurulmaz):** içgüdüler, `verify`, `doctor`,
Net-ROI, CI matrisi, `install/repair`. Bunlar sırayla FAZ 2-5.

**Canlı doğrulama YAPILDI** (`docs/KANITLAR.md` D1-D5): gerçek Claude Code 2.1.318'de kalkan varsayılan ve Auto Mode'da çalışıyor, ekstra tur yok.
Sınırlar: başsız kip, tek sürüm, haiku.

## 2. Resmi belgeyle doğrulanan gerçekler (Claude Code hooks reference, 29 Kasım 2026'da çekildi)

- Her kancaya `permission_mode` gelir (`default|plan|acceptEdits|auto|dontAsk|bypassPermissions`).
- `PreToolUse` exit 2 çağrıyı engeller (başka kanca "allow" dese bile). Exit 1 ENGELLEMEZ.
- Auto Mode'da `updatedInput` + `permissionDecision` olmadan dönersen çağrı şu metinle reddedilir: *"a hook changed this call's input after auto mode
  reviewed it"*. Anayasa Saldırı 1'in dayandığı kaza gerçek.
- `permissionDecision` değerleri `allow|deny|ask|defer`. Auto Mode'da `ask` izin istemine gider, sınıflandırıcıya değil.
- Kanca girişi anahtarları: `type, if, command, args, timeout, statusMessage, once, async, asyncRewake, shell, onFailure` (+ matcher grubunda `matcher, hooks`).
- `SessionEnd` kancalarının varsayılan bütçesi **1,5 sn** (`CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS` ile artar). `PreCompact` stdout'u sıkıştırma
  talimatı olarak kullanılır (en çok 10.000 karakter). `SessionStart` `source` değerleri: `startup|resume|clear|compact|fork`.
- `PostToolUse` çıktısında `updatedToolOutput` var: modelin göreceği araç çıktısını DEĞİŞTİRİR (araç şekline uymalı: Bash için
  `stdout, stderr, interrupted, isImage`). `additionalContext` ve `classifierContext` de var.

## 3. Anayasa düzeltmeleri (kendi fikrimize saldırı, ölçüm/belge ile)

| # | Anayasa iddiası | Bulgu | Karar |
|---|---|---|---|
| 1 | Giriş `python -I -m kerno.hooks.dispatcher` | `-I`, kullanıcı site-packages ve PYTHONPATH'i yok sayar: `pip install --user` ile kurulan paket **import edilemez**. | Dosya yolundan çalışan `bin/kerno_hook.py`; kendi `src` yolunu ekler. Komut `python -I -S <yol> <olay>` (saf stdlib: `site` gereksiz, daha hızlı). |
| 2 | Hızlı yol < 35 ms (Windows) | Bu makinede `python -I -S -c pass` taban gecikmesi **39 ms**. Ölçülen: ilk sürüm 173 ms; `import json` ~40 ms (`re`→`enum`/`functools`/`collections` zinciri). | `json`/`re` hızlı yoldan çıkarıldı: **59-60 ms** (Python tabanı + ~20 ms). Mutlak 35 ms hedefi fiziksel olarak imkansız; hedef "taban + 25 ms". |
| 3 | `async` kanca ile sıkıştırma | Async kanca arka planda çalışır; modelin göreceği çıktıyı değiştiremez. | Sıkıştırma SENKRON `PostToolUse` + `updatedToolOutput` ile (aşağıda 4). İndeksleme async olabilir. |
| 4 | Çift turu önlemek için `kerno run` sarmalayıcı + Read'i engelleme | `updatedToolOutput` ile komut sarmaya gerek kalmayabilir: araç ZATEN onaylanıp çalıştıktan sonra çıktı küçültülür, Auto Mode yeniden değerlendirmesi yok, ekstra tur yok. | **DOĞRULANDI (KANITLAR D2):** 11,8 KB ve 27,7 KB çıktı 404 karaktere indi, ekstra tur yok. `kerno run` yalnız elle/CI kullanımına kalır. |
| 5 | SessionEnd `timeout: 10` | Varsayılan bütçe 1,5 sn; 10 yazmak işe yaramaz. | SessionEnd işi < 300 ms tutulur; ağır iş PreCompact/Stop'ta yapılır. |
| 6 | SessionStart yalnız oturum açılışında | `compact` ve `clear` sonrası da `SessionStart` çalışır (`source`). | Kapsül compact sonrası otomatik yeniden enjekte edilir; ek komut gerekmez. |
| 7 | PreCompact yalnız diske yazar | PreCompact stdout'u sıkıştırma talimatı olur. | Anayasa'da yok: "şunları koru" talimatı üretilecek (FAZ 3). |
| 8 | `hooks.json` komut `argv` dizisi asla | Resmi belgede `args` alanı artık var (exec formu). | Kerno yine düz string yazar (Git Bash/PowerShell farkı için), ama doğrulayıcı `args`'i geçerli anahtar sayar. |
| 9 | Fail-open (her hata exit 0) | Bozuk guard sessizce HER ŞEYİ geçirir (geliştirme sırasında bir sözdizimi hatası tam bunu yaptı). | `hook_errors.log` izi (64 KB sınırlı) + testler; FAZ 5 `doctor` bunu okuyup KIRMIZI verecek. |
| 10 | Plugin manifesti + `${CLAUDE_PLUGIN_ROOT}` | Belgede bu değişkenin adı geçiyor, plugin yükleme kuralları bu çekimde doğrulanamadı. | `hooks/hooks.json` ve `plugin.json` var ama **plugin yolu DOĞRULANMADI**; ana kurulum yolu `settings` + mutlak yol (`print-hooks`). |
| 12 | Büyük çıktıyı Kerno kurtarır | Claude Code 30.000 karakterde kendisi keser ve `<persisted-output>` ile dosyaya yazar (`persistedOutputPath` kancaya gelir). | Kerno'nun değeri 2-30 KB bandı + özet kalitesi + FTS5 arama; >30 KB'ta kesilmiş çıktıyı özetle ve kaydedilen dosyayı indeksle. |
| 13 | Başarısız komut da aynı yoldan sıkıştırılır | Son 3 canlı denemede exit≠0 `PostToolUseFailure` tetikledi ve o olay `updatedToolOutput`'u UYGULAMIYOR (D7). Claude Code başarısız çıktıyı ~10 KB'a kendisi keser. | Başarılı komutlar sıkıştırılır; başarısızlar yerel tavanda kalır. `EXIT_CODE=` satırı korunur (D3 varyantı için). |
| 14 | Auto Mode `updatedInput` kazası | Başsız auto'da yeniden üretilemedi; ama sessiz yeniden yazma modeli 7 tura sürükledi (D4). | Kerno komutu asla yeniden yazmaz (gerekçe güçlendi). |
| 11 | Rakip rakamları (ECC 310k yıldız, rtk #4627, context-mode lisansı...) | Bu oturumda doğrulanamadı. | README ve yayında bu rakamlar kullanılmaz; yalnızca ölçtüklerimiz yazılır. |

## 5. Sıradaki adımlar

1. ~~FAZ 1 kapanışı~~ TAMAM.
2. ~~FAZ 2~~ **TAMAM (canlı doğrulandı, KANITLAR D8-D9):** ✓ özetleyiciler taşındı (+ büyük/küçük harf hatası düzeltildi), ✓ `PostToolUse` handler canlı (-85% ölçüldü, sır maskeleme canlı). Kalan: FTS5 şeması (migrasyon 2) + `kerno search` (özetin ham halini geri açma), `kerno run` (elle/CI), kaydedilmiş >30 KB çıktı dosyasını (`persistedOutputPath`) indeksleme.
3. ~~FAZ 3~~ **TAMAM** (bölüm 8).
4. ~~FAZ 4~~ **TAMAM (canlı doğrulandı: KANITLAR D13-D14)** — bölüm 10.
5. ~~FAZ 5~~ **TAMAM (v0.1.0, canlı doğrulandı: KANITLAR D15-D16)** — bölüm 12.

## 6. FAZ 2 kapanışı (29 Kasım 2026, bağımsız depoya taşındıktan sonra)

| Parça | Dosya | Kanıt |
|---|---|---|
| Aç-kapa deposu (SQLite WAL, FTS5 BM25, son 50 koşu / 25 MB, redaksiyonlu) | `db.py` migrasyon 2, `runner/store.py` | testler + D8 |
| `kerno run -- <komut>` (çıkış kodu birebir, 124 zaman aşımı, ağaç öldürme, .cmd sarma) | `runner/executor.py` | testler + D9 |
| `kerno query "<terim>" --id N` ve `--lines A-B` (4000 karakter tavanı, FTS sözdizimi karakterlerine dayanıklı) | `runner/search.py`, `__main__.py` | testler + D8 |
| PostToolUse: başlık en başta, 30K+ için özet + tam dosya indeksleme | `hooks/post_tool.py` | D8 |

**Düzeltmeler bu turda:** (1) altyazıyı sona koymak 2 KB önizlemede kayboluyordu, başa alındı; (2) kanca yalnızca 30K karaktere kesik metni görür, ham metin `persistedOutputPath`'ten alınır;
(3) özetleyici tümü büyük harf `ERROR:` satırlarını kaçırıyordu; (4) başlıktaki bayt sayısı modelin gerçekten gördüğü metni göstermiyordu, sabit noktayla düzeltildi.

## 7. FAZ 3 başlangıç özeti (hazır)

Hedef: proje-izoleli oturum hafızası + dinamik 200K/1M pencere + faz-sınırı sıkıştırma önerisi. Doğrulanmış kısıtlar (docs'tan):
- `SessionStart` her `startup|resume|clear|compact|fork` olayında çalışır; `additionalContext` yapıştırılır (10.000 karakterin üstü dosyaya yazılıp 2.000 karakterlik önizleme olur: kapsül <= 3.500 karakter zaten uygun).
- `SessionEnd` bütçesi varsayılan **1,5 sn**: iş < 300 ms, ağır iş `PreCompact`'ta. `PreCompact` stdout'u (<= 10.000 karakter) sıkıştırma talimatı: "şunları koru" metni buraya.
- Proje kimliği: şimdi `store.project_id()` = cwd özeti. FAZ 3'te git kökü + `remote.origin.url` + dal; `command_runs.project_id` zaten var (`query` henüz proje süzmüyor, FAZ 3'te eklenecek).
- Önce doğrulanacak (canlı): `SessionStart` kancasının başsız kipte ne zaman tetiklendiği; `PreCompact` stdout'unun gerçekten sıkıştırmayı etkilemesi.
- Telemetri tablosu hazır (`telemetry_events`); Net-ROI FAZ 5.

## 8. FAZ 3 kapanışı (canlı doğrulandı: KANITLAR D10-D12)

| Parça | Dosya | Kanıt |
|---|---|---|
| Kanonik proje kimliği `<repo>__<dal>__<hash8>` (repo kökü + dal; `.git/HEAD`'den, süreçsiz; bağlı worktree, detached HEAD, commit'siz depo, Windows büyük/küçük harf ve eğik çizgi) | `project.py` | 6 test |
| `kerno query` ve `--id` varsayılan olarak YALNIZ aktif projede; `--all-projects` açık bayrak; eski satırlar (12-hex cwd özeti) varsayılanda görünmez | `runner/search.py`, `db.py` migrasyon 3 | 4 test |
| Proje-izoleli kapsüller (atomik, sır maskeli, dosyadaki kimlik doğrulaması) | `memory/capsule.py`, `memory/gather.py` | 6 test |
| `SessionStart`: clear=0 bayt, compact=PreCompact anlık görüntüsü (<= 6 sa), startup/fork=kapsül, resume=<= 800 karakter, tavan 3.500 | `hooks/lifecycle.py` | D10, D12, matris testi |
| `PreCompact`: anlık görüntü + <= 4.000 karakter koruma talimatı | `hooks/lifecycle.py` | D12 |
| `SessionEnd`: hafif kapsül, 1,0 sn iç bütçe, 138 ms iş / 294 ms duvar | `hooks/lifecycle.py` | D11 |
| Dinamik 200K/1M ölçer + eşik başına tek satırlık öneri (65%, 80%), `additionalContext` | `pressure.py`, `hooks/post_tool.py` | 10 test |
| 5 kancalı `hooks.json` ve `print-hooks`, doğrulayıcıdan geçer | `hookconfig.py`, `hooks/hooks.json` | test |

**Kendi fikrime saldırı notları:** (1) `git` süreci Windows'ta ~140 ms: SessionEnd ilk halinde 456 ms'ydi, kimlik dosyadan okunarak ve `git status` paralelleştirilerek 138 ms'ye indi.
(2) `resume`'da konuşma zaten bağlamda; kapsül 800 karaktere sıkıştırıldı (belirtimde tam kapsül isteniyordu). (3) `clear` başsız kipte tetiklenemiyor, yalnız hermetik kanıt var.
(4) Gözlenen bağlam `context_tokens` ile yalnız `resume`'da gelir; diğer olaylarda transkriptin son `usage` satırından okunur (karşılaştırma: 32.600 vs 31-35K). Gerçek 1M oturumda
tek bir canlı ölçüm YAPILMADI; 200K->1M geçişi sentetik testle kanıtlı. (5) PostToolUse eşleştiricisi `Bash` yerine 7 araca genişledi (öneri tüm araçlarda eşik izler): Read için +18 ms (56 ms, taban 38 ms).
(6) `PreCompact` tek mesajlık oturumda tetiklenir ama sıkıştırma başarısız olur (`too_few_groups`): anlık görüntü yazılır, geri yükleme olmaz (doğru davranış).

## 9. FAZ 4 başlangıç özeti (hazır)

Hedef: `kerno verify` (5 faz) ve kanıta dayalı 0-LLM `instincts`. Hazır temel:
- Kanıt kaynağı olaylar: `command_runs` (kerno run: komut, çıkış kodu, proje) ve `telemetry_events`; **`fail -> fix -> pass` aday tespiti** için `kerno run` ardışık koşuları yeterli (aynı komut özeti,
  önce `exit != 0` sonra `exit == 0`). Hook yolundaki koşular çıkış kodu taşımıyor (`exit_code=NULL`): içgüdü kanıtı yalnız `kerno run` ve kullanıcı kaydından gelmeli.
- `project_id` kanonik: içgüdüler `project_active` kapsamında bununla izole edilir; `global` terfi için 2+ farklı `project_id` gerekir (`instincts` ve `instinct_evidence` tabloları migrasyon 4'te açılacak).
- Gizlilik: içgüdü metni de `redactor`'dan geçmeli; dışa aktarımda yol ve kod YOK (yalnız soyut `trigger -> action`).
- `verify` için proje türü tespiti: kök dosyaları (`pyproject.toml`, `package.json`, `Dockerfile`); testler `kerno run` motorundan geçirilerek kompakt çıktı ve gerçek çıkış kodu.
- Önce doğrulanacak: Windows'ta `ruff`/`mypy` yoksa `SKIP` davranışı; değişen-dosya kapsamı (`git diff --name-only`, süreç maliyeti ~140 ms hesaba katılmalı).

## 10. FAZ 4 kapanışı (29 Kasım 2026; canlı doğrulandı: KANITLAR D13-D14)

| Parça | Dosya | Kanıt |
|---|---|---|
| Migrasyon 4: `instincts`, `instinct_evidence`, `command_runs.command_norm` | `db.py` | testler |
| Kanıta dayalı içgüdü: ADAY yalnız `kerno run` fail -> pass (aynı normalize komut, aynı proje, çıkış kodlu); kanca koşularından ASLA uydurulmaz | `instincts/engine.py`, `runner/executor.py` | testler + D13 |
| `kerno instinct add/list/approve/reject/archive/promote/export`; metin ve özet redakte; dışa aktarımda yol ve kod yok; <= 10 kural, <= 1.200 karakter | `instincts/cli.py` | testler |
| Global terfi: >= 2 farklı `project_id` veya `--force` | `engine.promote` | testler |
| `SessionStart`: yalnız ONAYLI kurallar (proje + global); aday sızmaz; `clear` 0 bayt; toplam <= 3.500 | `hooks/lifecycle.py` | D13 |
| `kerno verify [--scope] [--json]`: lint, tipler, testler (`kerno run` üzerinden), sıfır-RCE tarayıcı, fark; araç yoksa AÇIK `SKIP` | `verify/pipeline.py`, `verify/scanner.py` | D14, testler |
| Read kancası gerileme testi + canlı Read | `tests/test_phase4_verify_and_instincts.py` | D14 notu |

Sapmalar (dürüst): (1) `verify` **5 fazlıdır** (talimat 5 faz istedi; Anayasa'daki "6 faz" ifadesi eskidir). (2) Anayasa'daki **30 günlük güven azalması** (decay) yapılmadı: talimatta yoktu,
kanıt sayısı (`confidence_count`) tutulur. (3) büyük bir özel depo üzerinde `verify` koşturulmadı (bu görevde dokunulmaz). (4) `mypy` bu makinede kurulu değil: tipler fazı `SKIP`.
(5) `pyproject.toml`'a ruff yapılandırması eklendi (E4/E7/E9/F): ruff 0.17.1'in varsayılanı 344 üslup uyarısı veriyordu.

## 11. FAZ 5 başlangıç özeti (hazır)

- Net-ROI `doctor`: telemetri tablosu hazır (`telemetry_events`); `hook_errors.log` okunup KIRMIZI/YEŞİL verilecek; ölü ağırlık = hiç tetiklenmeyen kural/kanca.
- `kerno install/repair/uninstall`: `print-hooks` çıktısı doğrulayıcıdan geçiyor; kullanıcı ayar dosyasına yazarken YEDEK al, mevcut kancalarla (ctx-slim, trim_output) çakışmayı tespit et.
- Benchmark: D2/D6 ölçümleri (-85%) ve hook gecikmeleri (Read +18 ms, SessionEnd 138 ms) tekrarlanabilir betiğe dönmeli.
- Açık kaynak hazırlığı: `LICENSE`, CI matrisi (Windows/Ubuntu/macOS x Python 3.10-3.13), `v0.1.0` etiketi; `verify` kendi CI adımı olarak.

## 12. FAZ 5 kapanışı: v0.1.0 (29 Kasım 2026; canlı doğrulandı: KANITLAR D15-D16)

Mimari güncelleme: kullanıcı Claude'u terminalde değil **Windows masaüstü uygulamasında (Code sekmesi)** kullanıyor; her yeni sohbet rastgele adlı bir `.claude/worktrees/<ad>` klasöründe ve geçici dalda açılıyor.

| Parça | Dosya | Kanıt |
|---|---|---|
| `repo_id` (tüm bağlı worktree'ler için aynı; `.git` -> `gitdir:` -> `commondir`, süreçsiz) ve `id` (worktree + dal) ayrımı | `project.py` | 4 test + D15 |
| İçgüdüler, saklanan koşular ve `kerno query` `repo_id` ile anahtarlı; oturum kapsülleri worktree bazlı kaldı; `clear` 0 bayt | `runner/store.py`, `instincts/`, `hooks/lifecycle.py`, `__main__.py` | testler + D15 |
| `kerno doctor [--json]`: kanca hataları (24 sa), Net-ROI, gecikme p50/p95, ölü ağırlık, çakışma (`ctx-slim`/`trim_output`/`rtk`); salt-okunur | `doctor.py` | 6 test + D15/D16 |
| `kerno install/repair/uninstall` (`--scope --profile --target --dry-run`): zaman damgalı yedek, atomik yazım, idempotent, yalnız Kerno'nun kayıtları, tam `sys.executable` yolu, 4 slash komutu | `installer.py`, `commands/*.md` | 6 test + D15 |
| Telemetri: PostToolUse süresi ve maskelenen sır sayısı | `hooks/post_tool.py` | doctor testi |
| `benchmarks/run_bench.py` -> `docs/BENCHMARKS.md` | `benchmarks/` | duman testi + gerçek koşu |
| CI (3 işletim sistemi x Python 3.10-3.13), `0.1.0`, `CONTRIBUTING.md`, `CHANGELOG.md`, İngilizce README | `.github/workflows/ci.yml`, `pyproject.toml` | yerel `pip install --target` duman testi; CI bu makinede ÇALIŞTIRILMADI |

Sapmalar ve dürüst notlar: (1) Eski `project_id` (dal bazlı) ile yazılmış satırlar ve içgüdüler artık varsayılanda görünmez (`--all-projects`); gerçek kullanıcı verisi yoktu, çünkü Kerno henüz kurulu değildi.
(2) `doctor` ham baytı kancanın aldığı kadar sayar: Claude Code 30.000 karakterden uzun çıktıyı dosyaya yazdığı için o çıktılarda tasarruf eksik gösterilir. (3) Blocked-komut p95 = 2 sn tek bir açıklanamayan sıçramaydı; 8 tekrarda yok.
(4) GitHub Actions matrisi yazıldı ama bu makinede koşturulamaz (push yasak). (5) `v0.1.0` etiketi yereldedir, push edilmedi. (6) büyük bir özel depo üzerinde yalnız `doctor` ve `install --dry-run` çalıştı: ayar dosyalarının SHA-256 özeti öncesi/sonrası aynı.

## 13. v0.2.0 kapanışı (29 Kasım 2026; canlı doğrulandı: KANITLAR D18-D20)

| Parça | Dosya | Kanıt |
|---|---|---|
| Eski çakışan hafıza kancalarının temizliği (yedekli); `kerno install --migrate` | `installer.py` | KANITLAR D16b, test |
| Net-ROI = kazanılan token - ret cezası (8.000/ret) - enjekte edilen token; `NET_NEGATIVE`, `DEAD_WEIGHT` (7 gün) | `doctor.py`, `hooks/pre_tool.py` | 3 test + D19 |
| Faz-farkındalıklı sıkıştırma önerisi: 200K %55/%75, 1M %35/%55; öneri faz sınırında, kritik anda hemen; eşik başına 1 kez | `pressure.py`, `instincts/engine.py` (`mark_boundary`) | 8 test, canlı görüldü |
| Sembol motoru: `kerno map`, `kerno sym`, artımlı, 256 KB tavanı, kod çalıştırmaz (migrasyon 5) | `symbols/indexer.py`, `symbols/views.py` | 10 test + D18 + benchmark |
| `kerno query --file`, `--scope events`, 40 KB Read reddinde yönlendirme; olay dizini `repo_id` izoleli | `symbols/views.py`, `memory/events.py`, `shield/guard.py` | 5 test + D18/D19 |
| İçgüdü matematiği (0,45/0,85, +0,15, -0,25, 30 gün -0,05, tavan 0,95, enjeksiyon >= 0,60, global >= 0,80 + 2 repo), `guard_block`, `import`, `confirm`, `contradict` (migrasyon 6) | `instincts/` | 7 test |
| `kerno session save/load/list/delete` | `memory/notes.py` | test |
| `verify` ek uyarılar: `timeout=`suz subprocess, sayısal IDOR rota, `patch_*.py`, > 2 MB ikili, karışık satır sonu; `--skip <faz>` | `verify/` | 3 test + D20 |
| 6 slash komutu (`/kerno-map`, `/kerno-sym` eklendi) | `commands/` | test |

Kendi kullanımımızdan çıkan düzeltmeler (Kerno canlıyken kendi çıktımı görünce): redactor `BUDGET_TOKENS = 1500`, `re.compile(`, `= None` gibi kodu maskeliyordu; kanca küçük çıktıyı başlıkla UZATIYORDU (373 -> 446 bayt). İkisi de düzeltildi, testli.

Sapmalar ve dürüst notlar: (1) `telemetry_events` zaten `injected_chars` ve `denial_penalty` taşıyordu (migrasyon 1); "migrasyon 5" yalnız sembol/olay tablolarını getirdi, içgüdü sütunları migrasyon 6'da. (2) Sembol dizini `repo_id` anahtarlıdır: aynı depoda iki worktree sırayla taranırsa dizin son taranana göre yenilenir (her sorgu önce kendi kökünü artımlı tarar, yanlış sonuç vermez ama iki worktree ping-pong yaparsa yavaşlar).
(3) İlk `kerno map` taraması 150 dosya / 1.800 fonksiyonda 3,5 sn (dosya başına ~23 ms, çoğu SQLite + FTS tetikleyicisi); artımlı 262 ms. (4) Ret cezası modeli bilinçli kaba: koruma tek bir reddi bile "kayıp tur" sayar; D18'de ret yararlı yönlendirme oldu ama doctor yine NET_NEGATIVE verir. (5) büyük bir özel depo üzerinde `verify` yalnız `--skip tests` ile çalıştı (3.800 test koşturulmadı); ruff `RUFF_NO_CACHE=true`; depo öncesi/sonrası özet aynı. (6) Taramada `.claude/worktrees` atlanıyor (önceden 18 kopya yüzünden dakikalarca sürüyordu).
(7) GitHub Actions bu makinede yine koşturulmadı; etiket yerel.

## 14. v0.2.1: Net-ROI kalibrasyonu (29 Kasım 2026)

D19'da görülen sahte `NET_NEGATIVE` düzeltildi: 40 KB üstü `Read` engeli artık `redirect` (ceza 0; `redirect_count` ve `avoided_bytes` ayrı satırda, net'e eklenmez). Gerçek reddin (yıkıcı komut, sır dosyası) 8.000 token cezası ve `NET_NEGATIVE` bayrağı aynen duruyor. Yönlendirmeden `guard_block` adayı artık üretilmiyor. 2 yeni test.

## 15. v0.2.2: saha dondurması öncesi son cila (29 Kasım 2026)

| Parça | Dosya | Kanıt |
|---|---|---|
| Config-protection kalkanı (ruff/eslint/tsconfig/pre-commit/flake8/mypy/pyproject): `ask`, ceza yok; `minimal`'de kapalı | `shield/guard.py`, `hooks/pre_tool.py` | `tests/test_version_and_v022.py` |
| `KERNO_DISABLED` (7 bileşen), bilinmeyen ad `doctor`'da `WARN` | `config.py`, `doctor.py`, hook'lar, `runner/executor.py` | aynı test dosyası |
| Sürüm tutarlılık testi; `plugin.json` 0.0.1'de kalmıştı, düzeltildi | `.claude-plugin/plugin.json` | aynı test dosyası |

Dürüst notlar: (1) `pyproject.toml` için standart profilde yalnız ruff/mypy/pytest ayarı içeren dosyalar sorulur (yoksa sürüm artırımı bile soru olurdu); `strict` hepsini sorar. (2) Kalkan 'dosyaya yazmayı' engellemez, yalnız onay ister; `Bash` ile `sed -i ruff.toml` gibi dolaylı yazım kapsam dışıdır. (3) `büyük bir özel depo/CLAUDE.md` içinde `ctx-slim`/`trim_output`/`session_memory` anlatımı bulunamadı (ayrıntı: rapor).

## 16. v0.3.0: iş akışı beyni, `audit`, `budget`, `verify --changed`, `doctor --fix` (30 Kasım 2026; D21-D23)

| Parça | Dosya | Kanıt |
|---|---|---|
| Migrasyon 7 `spec_capsules`; `kerno spec`; aktif spek `startup/fork/compact` kapsülünde (<= 450, toplam <= 3.500) | `memory/specs.py`, `hooks/lifecycle.py` | test |
| `verify --changed [--base]` | `verify/pipeline.py` | test + D21 |
| `kerno audit` (sır değeri basmaz) | `audit/` | test + D23 |
| `kerno budget` | `budget/` | test + D23 |
| `doctor --fix [--dry-run]` | `doctor_fix.py` | test |
| 15 slash komutu, 4 kural kartı (`kerno rules`) | `commands/`, `rules/` | bayt bütçesi testi + D22 |
| `strict` profilde ikinci geniş `Grep` için tek ipucu (`grep_nudge`) | `hooks/post_tool.py` | test |
| OSS gizlilik testi; taslak anayasa git takibinden çıkarıldı (dosya diskte) | `.gitignore`, testler | `test_oss_privacy_clean` |

Dürüst sınırlar: (1) `--base` verildiğinde commit'lenmemiş değişiklikler de dahildir (kapı bir şeyi sessizce atlamasın). (2) `--changed` tip ve test koşmaz.
(3) "0 isabetli aday" = güveni hiç aday değerinin üstüne çıkmamış ve 90+ gün hareketsiz. (4) `budget` token = bayt/4 tahminidir; MCP şemaları ölçülemez.
(5) `audit` desen tabanlıdır: temiz puan güvenlik garantisi değildir; `.dockerignore` eşleşmesi yaklaşık uygulanır.
(6) ÖNEMLİ: eski commit'ler (git geçmişi) özel adları hâlâ içerir. Herkese açmadan önce geçmiş tek commit'e indirilmeli veya yeniden yazılmalı.

## 17. v0.4.0: isteğe bağlı çapraz-model uzmanları (30 Kasım 2026; canlı koşu BEKLİYOR)

| Parça | Dosya | Kanıt |
|---|---|---|
| `.env` okuyucu, `.env.example` | `envfile.py` | test |
| Migrasyon 8 `llm_usage`, kontrol-et-ve-ayır (paralel iki süreç tavanı birlikte aşamaz) | `db.py`, `llm/client.py` | test |
| Fiyat hesabı (yoğun/yoğun dışı) | `llm/pricing.py` | test; kaynak resmi belge |
| `scout`, `critique`, `eye`, `distill` | `llm/` | hermetik testler |
| `doctor` LLM BUDGET; 19 slash komutu | `doctor.py`, `commands/` | test |

Dürüst sınırlar: (1) Canlı API ile hiç koşulmadı (KANITLAR D24-D26 SKIP). (2) Tavan "harcanan >= tavan" kuralıdır: son izinli istek tavanı en fazla bir
istek maliyeti kadar aşabilir. (3) Çin resmi tatilleri modellenmez (maliyet fazla tahmin edilir). (4) Bilinmeyen model için kasıtlı yüksek fiyat varsayılır.
(5) Redaksiyon desen tabanlıdır; ekran görüntüleri redakte EDİLEMEZ. (6) `critique` bulguları ikinci bir modelin iddiasıdır, kodla doğrulanmalıdır.

Güncelleme: canlı koşuda `critique` ve `eye` geçti, `scout` geçersiz JSON aldı (KANITLAR D24-D26); `scout` canlı olarak henüz DOĞRULANMADI.

Güncelleme 2: ikinci canlı koşuda `critique`, `scout`, `eye` üçü de geçti (KANITLAR D24-D26). `distill` canlı koşulmadı.

## 18. v1.0.0: sertleştirme ve açık kaynak paketi (30 Kasım 2026)

| Parça | Dosya | Kanıt |
|---|---|---|
| Katmanlı JSON çıkarıcı; `scout` tek retry (tavan yeniden kontrol edilir) | `llm/client.py`, `llm/scout.py` | test + D25 |
| `eye`: `struct` ile boyut; bölge + yüzde kutu; piksel konumu temizliği; `low_contrast_text` | `llm/eye.py`, `llm/prompts.py` | test + D26 |
| `distill` canlı | `benchmarks/live_llm_smoke.py` | D27 |
| `SECURITY.md`, `CONTRIBUTING.md`, İngilizce `README.md`, tek commit'li `release/v1.0.0` dalı | | gizlilik testi + geçmiş taraması |

Dürüst sınırlar: (1) CI hiç koşmadı (push yok); Linux/macOS doğrulanmadı, yerelde yalnız Python 3.12 var. (2) Serbest metindeki piksel temizliği desen
tabanlıdır: alışılmadık bir yazım kaçabilir; yapılandırılmış `bbox_pct` ise deterministik olarak 0-100'e kırpılır. (3) YAYINDA yalnız `release/v1.0.0` dalı
gönderilmeli; `v1.0.0` etiketi ve `main` eski özel geçmişi taşır.

## 19. v1.0.1: üretim zırhlama (30 Kasım 2026; yalnız hermetik testler ve salt-okunur kontroller, canlı LLM yok)

Dal izolasyonlu spek (migrasyon 9), oturum/dal bazlı sıkıştırma durumu, `session save` anlık görüntüsü, `worktree-info`, sağlayıcı yetenek matrisi,
güvenli FTS5, Go/Rust sembolleri, günlük budaması + WAL, tam-yığın `budget`, çift/ölü/kaymış kanca tespiti ve onarımı.

Sınırlar: (1) dalı kaydedilmemiş eski spekler her dalda geri düşüş olarak görünür; dalın kendi aktif speki varsa o öne geçer. (2) Anlık görüntü budanmayan
`session_notes` tablosunda tutulur, `session_events` yalnız arama içindir. (3) openai/openrouter/ollama yalnız sahte sunucuyla denendi.
(4) Eski kök testleri artık yalıtılmış bir kullanıcı klasörüyle koşar; bir `Path.home` yaması yeni modülü hedefler. Hiçbir doğrulama gevşetilmedi.

## 20. v1.1.0: paketleme, kanıt kapısı, impact, kapalı döngü, demo (30 Kasım 2026)

Bilinen mimari sınırlar: (1) `impact` büyük depoda yavaş (kalıcı kenar tablosu ve git dizinine dayalı değişiklik tespiti gerekir). (2) Kanıt kapısı "değişiklikten
sonra bir şey geçti mi" bakar; ilgili testin koşup koşmadığını bilmez (`pytest -k tek_test` de yeşil sayılır). (3) Yineleme cezası TDD'nin kırmızı adımıyla
karışabilir; günde bir kezle sınırlandı. (4) `reject` durumu `archived` yapılmadı: `rejected` kalır (bir daha önerilmez). (5) `git commit` kapısı yalnız ajanın
`Bash` aracını görür.
