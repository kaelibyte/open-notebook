#!/usr/bin/env python3
"""Add the marker/MinerU settings strings to every non-English locale.

The locale parity test requires identical keys across all languages, so a new
UI string must land in all of them. This script is idempotent: it inserts the
block after the enableDoclingHint anchor and does nothing if the keys already
exist, so it can be rerun after adding another string.
"""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1] / "src" / "lib" / "locales"

STRINGS = {
    "bn-IN": (
        "Marker",
        "MinerU (হোস্টেড API)",
        "Marker ঐচ্ছিক। OPEN_NOTEBOOK_ENABLE_MARKER=true দিয়ে সক্রিয় করুন — এটি প্রথম চালুর সময় ইনস্টল হয় এবং প্রথম PDF-এ মডেল ডাউনলোড করে। এটি ছাড়া PDF সরাসরি MinerU বা সাধারণ এক্সট্র্যাক্টরে যায়।",
        "MinerU API টোকেন",
        "Marker পড়তে না পারা PDF-এর জন্য ঐচ্ছিক ফলব্যাক। mineru.net থেকে টোকেন নিন; PDF হোস্টেড MinerU সেবায় আপলোড হয়, তাই গোপনীয় নথিতে ব্যবহারের আগে সেটি বিবেচনা করুন।",
        "একটি MinerU টোকেন সংরক্ষিত আছে। এটি রাখতে খালি রাখুন, অথবা নিচে মুছে দিন।",
        "MinerU টোকেন মুছুন",
    ),
    "ca-ES": (
        "Marker",
        "MinerU (API allotjada)",
        "El Marker és opcional. Activa'l amb OPEN_NOTEBOOK_ENABLE_MARKER=true — s'instal·la en la primera arrencada i descarrega models al primer PDF. Sense ell, els PDF van directament a MinerU o a l'extractor bàsic.",
        "Token de l'API de MinerU",
        "Fallback opcional per als PDF que el Marker no pot llegir. Obtén un token a mineru.net; els PDF s'envien al servei MinerU allotjat, així que no l'usis amb documents confidencials si no ho acceptes.",
        "Hi ha un token MinerU desat. Deixa-ho buit per conservar-lo o esborra'l a continuació.",
        "Esborra el token MinerU",
    ),
    "de-DE": (
        "Marker",
        "MinerU (gehostete API)",
        "Marker ist optional. Aktiviere es mit OPEN_NOTEBOOK_ENABLE_MARKER=true — es wird beim ersten Start installiert und lädt beim ersten PDF die Modelle. Ohne Marker gehen PDFs direkt an MinerU oder den einfachen Extraktor.",
        "MinerU-API-Token",
        "Optionaler Fallback für PDFs, die Marker nicht lesen kann. Hole ein Token auf mineru.net; PDFs werden an den gehosteten MinerU-Dienst hochgeladen. Verwende es daher nicht für vertrauliche Dokumente, wenn du damit nicht einverstanden bist.",
        "Ein MinerU-Token ist gespeichert. Leer lassen, um es zu behalten, oder unten löschen.",
        "MinerU-Token löschen",
    ),
    "es-ES": (
        "Marker",
        "MinerU (API alojada)",
        "Marker es opcional. Actívalo con OPEN_NOTEBOOK_ENABLE_MARKER=true — se instala en el primer arranque y descarga modelos en el primer PDF. Sin él, los PDF van directamente a MinerU o al extractor básico.",
        "Token de la API de MinerU",
        "Fallback opcional para PDF que Marker no puede leer. Obtén un token en mineru.net; los PDF se suben al servicio MinerU alojado, así que no lo uses con documentos confidenciales salvo que lo aceptes.",
        "Hay un token de MinerU guardado. Déjalo vacío para conservarlo o bórralo abajo.",
        "Borrar token de MinerU",
    ),
    "fr-FR": (
        "Marker",
        "MinerU (API hébergée)",
        "Le Marker est facultatif. Activez-le avec OPEN_NOTEBOOK_ENABLE_MARKER=true — il s'installe au premier démarrage et télécharge les modèles au premier PDF. Sans lui, les PDF vont directement vers MinerU ou l'extracteur basique.",
        "Jeton de l'API MinerU",
        "Repli facultatif pour les PDF que le Marker ne peut pas lire. Obtenez un jeton sur mineru.net ; les PDF sont envoyés au service MinerU hébergé, donc ne l'utilisez pas pour des documents confidentiels sans l'accepter.",
        "Un jeton MinerU est enregistré. Laissez vide pour le conserver, ou effacez-le ci-dessous.",
        "Effacer le jeton MinerU",
    ),
    "it-IT": (
        "Marker",
        "MinerU (API ospitata)",
        "Marker è facoltativo. Abilitalo con OPEN_NOTEBOOK_ENABLE_MARKER=true — viene installato al primo avvio e scarica i modelli al primo PDF. Senza di esso, i PDF vanno direttamente a MinerU o all'estrattore semplice.",
        "Token dell'API MinerU",
        "Fallback facoltativo per i PDF che Marker non riesce a leggere. Ottieni un token su mineru.net; i PDF vengono caricati sul servizio MinerU ospitato, quindi non usarlo per documenti riservati se non lo accetti.",
        "È salvato un token MinerU. Lascia vuoto per mantenerlo o cancella qui sotto.",
        "Cancella token MinerU",
    ),
    "ja-JP": (
        "Marker",
        "MinerU（ホスト版 API）",
        "Marker は任意です。OPEN_NOTEBOOK_ENABLE_MARKER=true で有効化すると、初回起動時にインストールされ、最初の PDF でモデルをダウンロードします。有効でない場合、PDF は MinerU または基本エクストラクターに直接送られます。",
        "MinerU API トークン",
        "Marker が読めない PDF 用の任意のフォールバックです。mineru.net でトークンを取得してください。PDF はホスト版 MinerU サービスへアップロードされるため、機密文書での使用はご承知のうえで行ってください。",
        "MinerU トークンが保存されています。空欄のままにすると保持され、下のボタンで消去できます。",
        "MinerU トークンを消去",
    ),
    "pl-PL": (
        "Marker",
        "MinerU (hostowane API)",
        "Marker jest opcjonalny. Włącz go za pomocą OPEN_NOTEBOOK_ENABLE_MARKER=true — instaluje się przy pierwszym uruchomieniu i pobiera modele przy pierwszym PDF. Bez niego PDF-y trafiają bezpośrednio do MinerU lub prostego ekstraktora.",
        "Token API MinerU",
        "Opcjonalny fallback dla PDF-ów, których Marker nie potrafi odczytać. Uzyskaj token na mineru.net; PDF-y są wysyłane do hostowanej usługi MinerU, więc nie używaj go do dokumentów poufnych, jeśli tego nie akceptujesz.",
        "Zapisany jest token MinerU. Pozostaw puste, aby go zachować, lub wyczyść poniżej.",
        "Wyczyść token MinerU",
    ),
    "pt-BR": (
        "Marker",
        "MinerU (API hospedada)",
        "O Marker é opcional. Ative-o com OPEN_NOTEBOOK_ENABLE_MARKER=true — ele é instalado no primeiro início e baixa os modelos no primeiro PDF. Sem ele, os PDFs vão direto para o MinerU ou para o extrator simples.",
        "Token da API do MinerU",
        "Fallback opcional para PDFs que o Marker não consegue ler. Obtenha um token em mineru.net; os PDFs são enviados ao serviço MinerU hospedado, então não o use para documentos confidenciais sem aceitar isso.",
        "Há um token do MinerU salvo. Deixe vazio para mantê-lo ou limpe abaixo.",
        "Limpar token do MinerU",
    ),
    "ru-RU": (
        "Marker",
        "MinerU (облачный API)",
        "Marker необязателен. Включите его с помощью OPEN_NOTEBOOK_ENABLE_MARKER=true — он устанавливается при первом запуске и скачивает модели при первом PDF. Без него PDF-файлы сразу идут в MinerU или в простой экстрактор.",
        "Токен API MinerU",
        "Необязательный резерв для PDF, которые Marker не может прочитать. Получите токен на mineru.net; PDF загружаются в облачный сервис MinerU, поэтому не используйте его для конфиденциальных документов, если вы с этим не согласны.",
        "Сохранён токен MinerU. Оставьте поле пустым, чтобы сохранить его, или удалите его ниже.",
        "Удалить токен MinerU",
    ),
    "tr-TR": (
        "Marker",
        "MinerU (barındırılan API)",
        "Marker isteğe bağlıdır. OPEN_NOTEBOOK_ENABLE_MARKER=true ile etkinleştirin — ilk açılışta kurulur ve ilk PDF'te modelleri indirir. Etkin değilse PDF'ler doğrudan MinerU'ya veya basit ayıklayıcıya gider.",
        "MinerU API jetonu",
        "Marker'ın okuyamadığı PDF'ler için isteğe bağlı yedek. mineru.net adresinden jeton alın; PDF'ler barındırılan MinerU hizmetine yüklenir, bu nedenle bunu kabul etmiyorsanız gizli belgeler için kullanmayın.",
        "Kayıtlı bir MinerU jetonu var. Tutmak için boş bırakın veya aşağıdan temizleyin.",
        "MinerU jetonunu temizle",
    ),
    "zh-CN": (
        "Marker",
        "MinerU（托管 API）",
        "Marker 为可选项。使用 OPEN_NOTEBOOK_ENABLE_MARKER=true 启用，首次启动时安装，并在处理第一个 PDF 时下载模型。未启用时，PDF 会直接交给 MinerU 或基础提取器。",
        "MinerU API 令牌",
        "Marker 无法读取的 PDF 的可选后备。请在 mineru.net 获取令牌；PDF 会上传到托管的 MinerU 服务，如不接受，请不要用于机密文档。",
        "已保存 MinerU 令牌。留空以保留，或在下方清除。",
        "清除 MinerU 令牌",
    ),
    "zh-TW": (
        "Marker",
        "MinerU（託管 API）",
        "Marker 為選用項目。使用 OPEN_NOTEBOOK_ENABLE_MARKER=true 啟用，首次啟動時安裝，並在處理第一個 PDF 時下載模型。未啟用時，PDF 會直接交給 MinerU 或基礎擷取器。",
        "MinerU API 權杖",
        "Marker 無法讀取 PDF 的選用後援。請在 mineru.net 取得權杖；PDF 會上傳到託管的 MinerU 服務，若不接受，請勿用於機密文件。",
        "已儲存 MinerU 權杖。留空以保留，或在下方清除。",
        "清除 MinerU 權杖",
    ),
}

ANCHOR = "    enableDoclingHint:"
ORDER = [
    "marker",
    "mineru",
    "enableMarkerHint",
    "mineruApiKey",
    "mineruApiKeyHint",
    "mineruApiKeyConfigured",
    "mineruClearApiKey",
]


def js_string(value: str) -> str:
    """Quote a value as a double-quoted JS string literal."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def main() -> int:
    changed = 0
    for code, values in STRINGS.items():
        path = ROOT / code / "index.ts"
        text = path.read_text(encoding="utf-8")
        if "mineruApiKey:" in text:
            print(f"{code}: already present, skipped")
            continue
        lines = text.splitlines(keepends=True)
        idx = next((i for i, line in enumerate(lines) if line.startswith(ANCHOR)), None)
        if idx is None:
            print(f"{code}: ANCHOR NOT FOUND — skipped", file=sys.stderr)
            continue
        block = "".join(
            f"    {key}: {js_string(value)},\n" for key, value in zip(ORDER, values)
        )
        lines.insert(idx + 1, block)
        path.write_text("".join(lines), encoding="utf-8")
        changed += 1
        print(f"{code}: inserted {len(ORDER)} keys")
    print(f"done: {changed} locale(s) updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
