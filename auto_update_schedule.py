import argparse
import hashlib
import io
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime

import requests

import build_timetable_index
import update_direttrici_from_gtfs

META_URL = "https://www.dati.lombardia.it/api/views/3z4k-mxz9.json"
DOWNLOAD_URL = "https://www.dati.lombardia.it/download/3z4k-mxz9/application%2Fzip"
ZIP_PATH = "trenord_gtfs.zip"
META_PATH = os.path.join("data", "gtfs_meta.json")
REQUIRED_GTFS_FILES = {"routes.txt", "trips.txt", "stop_times.txt", "stops.txt"}
HEADERS = {"User-Agent": "TrenordMonitorBot/1.0"}


def fetch_remote_meta():
    resp = requests.get(META_URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    data = resp.json()
    return {
        "id": data.get("id"),
        "blobId": data.get("blobId"),
        "blobFilename": data.get("blobFilename"),
        "blobFileSize": data.get("blobFileSize"),
        "viewLastModified": data.get("viewLastModified"),
    }


def load_local_meta():
    if not os.path.exists(META_PATH):
        return {}
    try:
        with open(META_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_local_meta(meta):
    os.makedirs(os.path.dirname(META_PATH), exist_ok=True)
    with open(META_PATH, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, ensure_ascii=False)


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_gtfs_zip(zip_bytes_or_path):
    with zipfile.ZipFile(zip_bytes_or_path, "r") as z:
        names = set(z.namelist())
        missing = REQUIRED_GTFS_FILES - names
        if missing:
            raise ValueError(f"ZIP GTFS incompleto, mancano: {sorted(missing)}")
        bad_file = z.testzip()
        if bad_file is not None:
            raise ValueError(f"ZIP GTFS corrotto al file: {bad_file}")
    return True


def download_gtfs(dest_path=ZIP_PATH):
    print(f"Scaricamento GTFS da {DOWNLOAD_URL}...")
    resp = requests.get(DOWNLOAD_URL, headers=HEADERS, timeout=60)
    resp.raise_for_status()

    # Valida prima in memoria / file temporaneo per non corrompere il file locale
    validate_gtfs_zip(io.BytesIO(resp.content))

    dir_name = os.path.dirname(os.path.abspath(dest_path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix="gtfs_", suffix=".zip", dir=dir_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(resp.content)
        shutil.move(tmp_path, dest_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    print(f"GTFS scaricato e validato ({len(resp.content)} byte) -> {dest_path}")
    return len(resp.content)


def main():
    parser = argparse.ArgumentParser(
        description="Controlla Open Data Regione Lombardia, scarica il GTFS Trenord aggiornato e aggiorna direttrici + indici orari."
    )
    parser.add_argument("--force", action="store_true", help="Forza download e rigenerazione anche se i metadati non sono cambiati")
    parser.add_argument("--check-only", action="store_true", help="Controlla solo se esiste una nuova versione senza modificare file")
    parser.add_argument("--skip-download", action="store_true", help="Usa il trenord_gtfs.zip locale senza scaricarlo")
    parser.add_argument("--active-days", type=int, default=14, help="Finestra fallback in giorni per filtrare corse scadute (0 = disabilitato)")
    args = parser.parse_args()

    local_meta = load_local_meta()
    remote_meta = None
    needs_download = False

    if not args.skip_download:
        try:
            remote_meta = fetch_remote_meta()
            lm_str = datetime.fromtimestamp(remote_meta["viewLastModified"]).isoformat() if remote_meta.get("viewLastModified") else "n/d"
            print(f"Metadati remoti: blobId={remote_meta.get('blobId')}, size={remote_meta.get('blobFileSize')}, modified={lm_str}")
        except Exception as e:
            print(f"[WARN] Impossibile leggere metadati remoti: {e}")

        if args.force or not os.path.exists(ZIP_PATH):
            needs_download = True
        elif remote_meta:
            if (
                remote_meta.get("blobId") != local_meta.get("blobId")
                or remote_meta.get("blobFileSize") != local_meta.get("blobFileSize")
                or remote_meta.get("viewLastModified") != local_meta.get("viewLastModified")
            ):
                needs_download = True
        else:
            needs_download = False

        if args.check_only:
            if needs_download:
                print("Aggiornamento GTFS DISPONIBILE su Open Data Regione Lombardia.")
            else:
                print("GTFS locale già aggiornato.")
            return

        if not needs_download and not args.force:
            print("Nessun nuovo GTFS rilevato rispetto all'ultima sincronizzazione. Nessuna modifica necessaria.")
            return

        download_gtfs(ZIP_PATH)

    if args.check_only:
        print("Modalità --check-only con --skip-download: nessuna operazione eseguita.")
        return

    print("\n--- Aggiornamento file direttrici/*.txt ---")
    res = update_direttrici_from_gtfs.update_direttrici(
        zip_path=ZIP_PATH,
        input_dir="direttrici",
        output_dir="direttrici",
        active_days=args.active_days,
    )

    print("\n--- Rigenerazione indici orari e stazioni ---")
    build_timetable_index.build_index(
        zip_path=ZIP_PATH,
        output_dir="data",
        active_days=args.active_days,
    )

    new_meta = {
        **(remote_meta or {}),
        "checked_at": datetime.now().isoformat(),
        "overall_max_date": res.get("overall_max"),
        "sha256": file_sha256(ZIP_PATH),
    }
    save_local_meta(new_meta)
    print(f"\nMetadati salvati in {META_PATH}. Aggiornamento completato!")


if __name__ == "__main__":
    main()
