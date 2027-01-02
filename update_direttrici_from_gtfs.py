import argparse
import csv
import glob
import io
import os
import zipfile
from datetime import datetime, timedelta

# Configurazione percorsi predefiniti
ZIP_PATH = "trenord_gtfs.zip"
INPUT_DIR = "direttrici"
OUTPUT_DIR = "direttrici_test_output"

# Mappatura dei servizi personalizzati ai nomi dei servizi GTFS
SERVICE_MAPPING = {
    'S34': 'S31',
    'R32': 'R25',
}

# Stazioni identificative per Direttrice 13 (Seregno - Carnate)
SEREGNO_STOP_ID = "S01318"
CARNATE_STOP_ID = "S01511"

BUS_ROUTE_IDS = {'Bus', 'TN_Bus'}
UNSPECIFIED_ROUTE_IDS = {'TN_Unspecified_Line'}


def get_active_service_ids(zip_ref, active_days=14):
    """
    Restituisce (active_service_ids, overall_max_date).
    Se la data odierna rientra nel range del feed GTFS, mantiene i service_id
    attivi nella finestra [oggi - 7gg, oggi + 30gg] (evitando sia corse estive/cantieri
    già scaduti sia corse future non ancora partite).
    Altrimenti usa gli ultimi `active_days` giorni del feed.
    """
    namelist = set(zip_ref.namelist())
    dates_per_sid = {}  # sid -> (min_date, max_date)

    if "calendar_dates.txt" in namelist:
        with zip_ref.open("calendar_dates.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                if row.get('exception_type', '1').strip() == '2':
                    continue
                sid = row['service_id'].strip()
                d = row['date'].strip()
                if sid not in dates_per_sid:
                    dates_per_sid[sid] = [d, d]
                else:
                    if d < dates_per_sid[sid][0]:
                        dates_per_sid[sid][0] = d
                    if d > dates_per_sid[sid][1]:
                        dates_per_sid[sid][1] = d

    if "calendar.txt" in namelist:
        with zip_ref.open("calendar.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                sid = row['service_id'].strip()
                sd = row.get('start_date', '').strip()
                ed = row.get('end_date', '').strip()
                if sd and ed:
                    if sid not in dates_per_sid:
                        dates_per_sid[sid] = [sd, ed]
                    else:
                        if sd < dates_per_sid[sid][0]:
                            dates_per_sid[sid][0] = sd
                        if ed > dates_per_sid[sid][1]:
                            dates_per_sid[sid][1] = ed

    if not dates_per_sid:
        return None, None

    overall_min = min(v[0] for v in dates_per_sid.values())
    overall_max = max(v[1] for v in dates_per_sid.values())
    if active_days is None or active_days <= 0:
        return set(dates_per_sid.keys()), overall_max

    today = datetime.now()
    today_str = today.strftime("%Y%m%d")
    if overall_min <= today_str <= overall_max:
        win_start = (today - timedelta(days=7)).strftime("%Y%m%d")
        win_end = (today + timedelta(days=30)).strftime("%Y%m%d")
        active_sids = {
            sid for sid, (sd, ed) in dates_per_sid.items()
            if ed >= win_start and sd <= win_end
        }
        print(f" - Filtro calendario GTFS: range={overall_min}-{overall_max}, finestra={win_start}-{win_end} ({len(active_sids)}/{len(dates_per_sid)} service_id attivi)")
    else:
        cutoff = (datetime.strptime(overall_max, "%Y%m%d") - timedelta(days=active_days)).strftime("%Y%m%d")
        active_sids = {sid for sid, (_, ed) in dates_per_sid.items() if ed >= cutoff}
        print(f" - Filtro calendario GTFS (feed storico/futuro): max_date={overall_max}, cutoff={cutoff} ({len(active_sids)}/{len(dates_per_sid)} service_id attivi)")
    return active_sids, overall_max


def extract_train_num(trip_short_name):
    if " - " in trip_short_name:
        return trip_short_name.split(" - ", 1)[1].strip()
    return trip_short_name.strip()


def load_gtfs_data(zip_path, active_days=14):
    routes = {}
    trip_origins = {}
    trip_stops = {}
    train_mappings = {}  # (service_name, train_num) -> origin_stop_id

    if not os.path.exists(zip_path):
        raise FileNotFoundError(f"File ZIP GTFS non trovato in: {zip_path}")

    print(f"Caricamento dati GTFS da {zip_path}...")
    with zipfile.ZipFile(zip_path, 'r') as zip_ref:
        active_sids, overall_max = get_active_service_ids(zip_ref, active_days=active_days)

        # 1. Carica routes
        print(" - Lettura routes.txt...")
        with zip_ref.open("routes.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                routes[row['route_id'].strip()] = row['route_short_name'].strip()

        # 2. Carica trips ed estrai i treni candidati
        print(" - Lettura trips.txt...")
        trip_candidates = {}  # trip_id -> (route_id, service_name, train_num)
        with zip_ref.open("trips.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                route_id = row['route_id'].strip()
                trip_short_name = row['trip_short_name'].strip()
                trip_id = row['trip_id'].strip()
                service_id = row.get('service_id', '').strip()

                if route_id in BUS_ROUTE_IDS:
                    continue

                if active_sids is not None and service_id not in active_sids:
                    continue

                train_num = extract_train_num(trip_short_name)
                if not train_num.isdigit():
                    continue

                service_name = routes.get(route_id, "")
                if not service_name:
                    continue

                trip_candidates[trip_id] = (route_id, service_name, train_num)

        # 3. Carica stop_times per trovare le origini di ciascun trip candidato
        print(" - Lettura stop_times.txt...")
        with zip_ref.open("stop_times.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                tid = row['trip_id'].strip()
                if tid not in trip_candidates:
                    continue
                sid = row['stop_id'].strip()
                seq = int(row['stop_sequence'])

                if tid not in trip_origins or seq < trip_origins[tid][1]:
                    trip_origins[tid] = (sid, seq)

                route_id = trip_candidates[tid][0]
                if route_id in UNSPECIFIED_ROUTE_IDS:
                    trip_stops.setdefault(tid, set()).add(sid)

        # 4. Costruisce mappatura finale (service_name, train_num) -> origin_stop_id
        for tid, (route_id, service_name, train_num) in trip_candidates.items():
            origin_info = trip_origins.get(tid)
            if not origin_info:
                continue
            origin_stop_id = origin_info[0]

            # Riconosce automaticamente la linea Seregno-Carnate (Direttrice 13)
            if route_id in UNSPECIFIED_ROUTE_IDS:
                stops_set = trip_stops.get(tid, set())
                num_int = int(train_num)
                if (SEREGNO_STOP_ID in stops_set and CARNATE_STOP_ID in stops_set) or (10250 <= num_int <= 10285):
                    service_name = 'R'
                else:
                    continue

            train_mappings[(service_name, train_num)] = origin_stop_id

    print(f"GTFS caricato con successo. Trovati {len(train_mappings)} accoppiamenti unici (Servizio, Numero) -> Origine.")
    return train_mappings, overall_max


def parse_existing_trains(block_lines):
    trains = set()
    for line in block_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        for token in stripped.replace(",", " ").replace(";", " ").split():
            num = token.split("-")[0].strip()
            if num.isdigit():
                trains.add(num)
    return trains


def format_train_lines(trains):
    odds = []
    evens = []
    for t in trains:
        num_part = int(t.split('-')[0])
        if num_part % 2 == 1:
            odds.append(t)
        else:
            evens.append(t)

    odds.sort(key=lambda x: int(x.split('-')[0]))
    evens.sort(key=lambda x: int(x.split('-')[0]))

    res = []
    if odds:
        res.append(", ".join(odds) + "\n")
    if evens:
        res.append(", ".join(evens) + "\n")
    return res


def get_train_lines(service_name, train_mappings):
    gtfs_service_name = SERVICE_MAPPING.get(service_name, service_name)
    trains = [f"{num}-{orig}" for (s, num), orig in train_mappings.items() if s == gtfs_service_name]
    if not trains:
        return [], set()
    return format_train_lines(trains), {t.split('-')[0] for t in trains}


def update_direttrici(zip_path=ZIP_PATH, input_dir=INPUT_DIR, output_dir=OUTPUT_DIR, active_days=14, preserve_empty=True):
    train_mappings, overall_max = load_gtfs_data(zip_path, active_days=active_days)

    os.makedirs(output_dir, exist_ok=True)
    input_files = sorted(glob.glob(os.path.join(input_dir, "*.txt")))
    if not input_files:
        print(f"Nessun file .txt trovato nella cartella {input_dir}.")
        return {"overall_max": overall_max, "changes": []}

    print(f"\nInizio elaborazione dei file delle direttrici (output: {output_dir})...")
    stats_updated = []
    changes = []

    for file_path in input_files:
        filename = os.path.basename(file_path)
        output_file_path = os.path.join(output_dir, filename)

        with open(file_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()

        new_lines = []
        in_service_block = False
        updated_services = []

        i = 0
        while i < len(lines):
            line = lines[i]
            stripped = line.strip()

            if stripped.startswith('# SERVIZIO:'):
                new_lines.append(line)
                in_service_block = True
                service_name = stripped.split('SERVIZIO:', 1)[1].strip()

                # Raccoglie le righe originali del blocco servizio
                j = i + 1
                original_block_lines = []
                while j < len(lines):
                    next_stripped = lines[j].strip()
                    if next_stripped.startswith('#'):
                        break
                    original_block_lines.append(lines[j])
                    j += 1

                old_nums = parse_existing_trains(original_block_lines)
                train_lines, new_nums = get_train_lines(service_name, train_mappings)

                if train_lines:
                    new_lines.append("\n")
                    for tl in train_lines:
                        new_lines.append(tl)
                        new_lines.append("\n")
                    added = sorted(new_nums - old_nums, key=int)
                    removed = sorted(old_nums - new_nums, key=int)
                    updated_services.append((service_name, len(new_nums)))
                    if added or removed:
                        changes.append({
                            "file": filename,
                            "service": service_name,
                            "added": added,
                            "removed": removed,
                            "total": len(new_nums),
                        })
                elif preserve_empty and old_nums:
                    # Non cancella i treni se il servizio non è mappato nel GTFS
                    print(f"   [WARN] {filename} / {service_name}: 0 treni nel GTFS, mantengo i {len(old_nums)} esistenti.")
                    new_lines.extend(original_block_lines)
                    updated_services.append((service_name, len(old_nums)))
                else:
                    new_lines.append("\n\n\n")
                    updated_services.append((service_name, 0))

                i = j
                continue

            if stripped.startswith('#') and not stripped.startswith('# SERVIZIO:'):
                in_service_block = False
                new_lines.append(line)
                i += 1
                continue

            if in_service_block:
                i += 1
            else:
                new_lines.append(line)
                i += 1

        with open(output_file_path, 'w', encoding='utf-8') as f:
            f.writelines(new_lines)

        if updated_services:
            stats_updated.append((filename, updated_services))

    print(f"\n=== RESOCONTO ELABORAZIONE (SALVATO IN {output_dir}/) ===")
    for fname, services in stats_updated:
        services_str = ", ".join([f"{s} ({count} treni)" for s, count in services])
        print(f" - {fname}: {services_str}")

    if changes:
        print("\n=== DIFFERENZE RILEVATE ===")
        for ch in changes:
            print(f" - {ch['file']} [{ch['service']}]: +{len(ch['added'])} / -{len(ch['removed'])} (totale {ch['total']})")
    else:
        print("\nNessuna differenza rilevata rispetto ai file attuali.")

    return {"overall_max": overall_max, "changes": changes}


def main():
    parser = argparse.ArgumentParser(description="Aggiorna i file direttrici/*.txt dal GTFS Trenord.")
    parser.add_argument("--zip", default=ZIP_PATH, help="Percorso del file trenord_gtfs.zip")
    parser.add_argument("--input-dir", default=INPUT_DIR, help="Cartella direttrici di input")
    parser.add_argument("--output-dir", default=OUTPUT_DIR, help="Cartella di output (ignorato se --apply)")
    parser.add_argument("--apply", action="store_true", help="Scrive direttamente in direttrici/")
    parser.add_argument("--active-days", type=int, default=14, help="Filtra i servizi attivi negli ultimi N giorni del feed (0 = disabilitato)")
    args = parser.parse_args()

    out_dir = args.input_dir if args.apply else args.output_dir
    update_direttrici(
        zip_path=args.zip,
        input_dir=args.input_dir,
        output_dir=out_dir,
        active_days=args.active_days,
    )


if __name__ == "__main__":
    main()
