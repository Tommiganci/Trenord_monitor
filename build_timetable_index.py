import argparse
import csv
import io
import json
import os
import zipfile
from datetime import datetime, timedelta

BUS_ROUTE_IDS = {'Bus', 'TN_Bus'}
UNSPECIFIED_ROUTE_IDS = {'TN_Unspecified_Line'}
SEREGNO_STOP_ID = "S01318"
CARNATE_STOP_ID = "S01511"


def get_active_service_ids(zip_ref, active_days=14):
    namelist = set(zip_ref.namelist())
    dates_per_sid = {}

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
        return None
    if active_days is None or active_days <= 0:
        return set(dates_per_sid.keys())

    overall_min = min(v[0] for v in dates_per_sid.values())
    overall_max = max(v[1] for v in dates_per_sid.values())
    today = datetime.now()
    today_str = today.strftime("%Y%m%d")
    if overall_min <= today_str <= overall_max:
        win_start = (today - timedelta(days=7)).strftime("%Y%m%d")
        win_end = (today + timedelta(days=30)).strftime("%Y%m%d")
        active_sids = {
            sid for sid, (sd, ed) in dates_per_sid.items()
            if ed >= win_start and sd <= win_end
        }
        print(f"   Active filter: range={overall_min}-{overall_max}, window={win_start}-{win_end} ({len(active_sids)}/{len(dates_per_sid)} service_id)")
    else:
        cutoff = (datetime.strptime(overall_max, "%Y%m%d") - timedelta(days=active_days)).strftime("%Y%m%d")
        active_sids = {sid for sid, (_, ed) in dates_per_sid.items() if ed >= cutoff}
        print(f"   Active filter: max_date={overall_max}, cutoff={cutoff} ({len(active_sids)}/{len(dates_per_sid)} service_id)")
    return active_sids


def build_index(zip_path=None, output_dir=None, active_days=14):
    if zip_path is None:
        zip_path = "trenord_gtfs.zip" if os.path.exists("trenord_gtfs.zip") else "monitor_treni/trenord_gtfs.zip"
    if output_dir is None:
        output_dir = "data" if os.path.exists("trenord_gtfs.zip") else "monitor_treni/data"
    os.makedirs(output_dir, exist_ok=True)

    stops_map = {}
    routes_map = {}
    trips_map = {}
    timetable = {}
    timetable_compressed = {}
    all_stations = set()

    print("1. Loading GTFS data...")
    with zipfile.ZipFile(zip_path, 'r') as zip_ref:
        active_sids = get_active_service_ids(zip_ref, active_days=active_days)

        # Read stops.txt
        with zip_ref.open("stops.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                stop_id = row['stop_id'].strip()
                stop_name = row['stop_name'].strip()
                stops_map[stop_id] = stop_name
                all_stations.add(stop_name)

        # Read routes.txt
        with zip_ref.open("routes.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                routes_map[row['route_id'].strip()] = row['route_short_name'].strip()

        # Read trips.txt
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

                if " - " in trip_short_name:
                    train_num = trip_short_name.split(" - ", 1)[1].strip()
                else:
                    train_num = trip_short_name

                if not train_num.isdigit():
                    continue

                line_name = routes_map.get(route_id, "")
                num_int = int(train_num)
                if route_id in UNSPECIFIED_ROUTE_IDS:
                    if 10250 <= num_int <= 10285:
                        line_name = "R"
                    else:
                        continue
                elif 10250 <= num_int <= 10285:
                    line_name = "R"

                trips_map[trip_id] = (train_num, line_name)

        # Read stop_times.txt
        print("2. Processing stop times...")
        with zip_ref.open("stop_times.txt") as f:
            reader = csv.DictReader(io.TextIOWrapper(f, encoding='utf-8'))
            for row in reader:
                trip_id = row['trip_id'].strip()
                if trip_id not in trips_map:
                    continue

                stop_id = row['stop_id'].strip()
                dep_time = row['departure_time'].strip()
                seq = int(row['stop_sequence'])

                train_num, line_name = trips_map[trip_id]
                stop_name = stops_map.get(stop_id)
                if not stop_name:
                    continue

                if stop_name not in timetable:
                    timetable[stop_name] = {}
                    timetable_compressed[stop_name] = {}

                dep_hm = dep_time[:5]

                if train_num in timetable[stop_name]:
                    if seq < timetable[stop_name][train_num]["seq"]:
                        timetable[stop_name][train_num] = {
                            "seq": seq,
                            "dep": dep_hm,
                            "line": line_name
                        }
                        timetable_compressed[stop_name][train_num] = [seq, dep_hm, line_name]
                else:
                    timetable[stop_name][train_num] = {
                        "seq": seq,
                        "dep": dep_hm,
                        "line": line_name
                    }
                    timetable_compressed[stop_name][train_num] = [seq, dep_hm, line_name]

    print(f"3. Saving files to {output_dir}...")
    with open(os.path.join(output_dir, "orari_tratte.json"), "w", encoding="utf-8") as f:
        json.dump(timetable, f, ensure_ascii=False, indent=2)

    with open(os.path.join(output_dir, "orari_tratte_compresso.json"), "w", encoding="utf-8") as f:
        json.dump(timetable_compressed, f, ensure_ascii=False)

    with open(os.path.join(output_dir, "stazioni.json"), "w", encoding="utf-8") as f:
        json.dump(sorted(list(all_stations)), f, ensure_ascii=False, indent=2)

    print(f"Finished! Extended: {len(timetable)} stazioni. Compressed index built successfully.")
    return len(timetable)


def main():
    parser = argparse.ArgumentParser(description="Genera gli indici orari dal GTFS Trenord.")
    parser.add_argument("--zip", default=None, help="Percorso del file trenord_gtfs.zip")
    parser.add_argument("--output-dir", default=None, help="Cartella di output (default: data/)")
    parser.add_argument("--active-days", type=int, default=14, help="Filtra i servizi attivi negli ultimi N giorni del feed (0 = disabilitato)")
    args = parser.parse_args()
    build_index(zip_path=args.zip, output_dir=args.output_dir, active_days=args.active_days)


if __name__ == "__main__":
    main()
