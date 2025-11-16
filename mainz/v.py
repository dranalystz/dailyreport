def algorithm_report_view_whole(request, name):

    def clean_phone_number(x):
        try:
            if pd.isna(x) or str(x).strip() == '':
                return ''
            phone = re.sub(r'[^\d.]', '', str(x).strip())
            phone = str(int(float(phone))).lstrip('0')
            return phone
        except (ValueError, TypeError):
            return ''

    print("=== START algorithm_report_view ===")
    print(f"Parameters: name={name}, division={division}, district={district}, upazila={upazila}")

    # === Load required files ===
    required_types = ['Location', 'Bid', 'Trip', 'Driver']
    files = {}
    for ftype in required_types:
        file_obj = TripDataUpload.objects.filter(file_type__iexact=ftype, name__icontains=name).order_by('-uploaded_at').first()
        if file_obj:
            files[ftype] = file_obj
            print(f"Loaded {ftype} file: {file_obj.file.name}")

    missing = [ft for ft in required_types if ft not in files]
    if missing:
        return render(request, 'tripdata/report.html', {'error': f"Missing files for: {', '.join(missing)}. Please upload all required files first.", 'name': name, 'upazila': upazila})

    # === Load single SFQ file ===
    sfq_file = TripDataUpload.objects.filter(file_type__iexact='SFQ').order_by('-uploaded_at').first()
    if not sfq_file:
        return render(request, 'tripdata/report.html', {'error': "SFQ file not found. Please upload one SFQ file.", 'name': name, 'upazila': upazila})
    print(f"Loaded SFQ file: {sfq_file.file.name}")

    # === Helper: clean Excel ===
    def clean_excel(path):
        df = pd.read_excel(path, engine='openpyxl')
        df.columns = df.columns.str.strip().str.replace(r'\s+', '_', regex=True).str.lower()
        df = df.applymap(lambda x: str(x).strip() if isinstance(x, str) else x)
        return df.dropna(how='all')

    # === Load and clean all files ===
    loc_df = clean_excel(files['Location'].file.path)
    bid_df = clean_excel(files['Bid'].file.path)
    trip_df = clean_excel(files['Trip'].file.path)
    driver_df = clean_excel(files['Driver'].file.path)
    sfq_df = clean_excel(sfq_file.file.path)
    
    print(f"Initial row counts - Location: {len(loc_df)}, Bid: {len(bid_df)}, Trip: {len(trip_df)}, Driver: {len(driver_df)}, SFQ: {len(sfq_df)}")

    # === CLEAN PHONE NUMBERS EARLY ===
    print("\n=== CLEANING PHONE NUMBERS ===")
    if 'mobile' in driver_df.columns:
        print(f"Sample driver_df.mobile before cleaning: {driver_df['mobile'].head(3).tolist()}")
        driver_df['mobile_clean'] = driver_df['mobile'].apply(clean_phone_number)
        print(f"Sample driver_df.mobile after cleaning: {driver_df['mobile_clean'].head(3).tolist()}")
        print(f"Driver phone numbers with valid data: {driver_df['mobile_clean'].ne('').sum()} / {len(driver_df)}")

    # === Remove test trips ===
    testdata_file = TripDataUpload.objects.filter(file_type='testdata').order_by('-uploaded_at').first()
    if testdata_file:
        testdata_df = pd.read_excel(testdata_file.file.path, usecols=['Testing Number'], engine='openpyxl')
        trip_df['clean_phone'] = trip_df['customer_phone_no'].apply(clean_phone_number)
        test_numbers = set(testdata_df['Testing Number'].apply(clean_phone_number).values)
        before_count = len(trip_df)
        trip_df = trip_df[~trip_df['clean_phone'].isin(test_numbers)]
        print(f"Removed {before_count - len(trip_df)} test trips. Remaining: {len(trip_df)}")
    else:
        print("TestData file not found. Skipping test trip removal.")

    # === Keep only one_way trips ===
    if 'trip_type' in trip_df.columns:
        before_count = len(trip_df)
        trip_df = trip_df[trip_df['trip_type'].str.lower() == 'one_way']
        print(f"Filtered to one_way trips. Removed {before_count - len(trip_df)}. Remaining: {len(trip_df)}")

    # === Merge Location + Driver ===
    driver_loc_df = pd.merge(driver_df, loc_df, left_on='present_thana', right_on='upazila', how='left')
    driver_loc_df.rename(columns={'lat': 'driver_lat', 'long': 'driver_long'}, inplace=True)
    driver_loc_df['mobile'] = driver_loc_df['mobile_clean']
    print(f"Driver+Location merge: {len(driver_loc_df)} rows")
    print(f"Drivers with coordinates: {driver_loc_df['driver_lat'].notnull().sum()}")
    print(f"Drivers with valid phone: {driver_loc_df['mobile'].ne('').sum()}")

    # === Merge Trip + Bid ===
    trip_bid_df = pd.merge(trip_df, bid_df, on='booking_id', how='left')
    trip_bid_df['car_type'] = trip_bid_df.get('car_type_x', trip_bid_df.get('car_type', None))
    print(f"Trip+Bid merge: {len(trip_bid_df)} rows")

    # === Find and rename driver phone columns ===
    possible_bid_cols = [c for c in trip_bid_df.columns if 'driver_phone_no' in c.lower() and c.endswith('_y')]
    possible_confirmed_cols = [c for c in trip_bid_df.columns if 'driver_phone_no' in c.lower() and c.endswith('_x')]
    
    if not possible_bid_cols:
        return render(request, 'tripdata/report.html', {'error': f"Bid driver_phone_no column not found. Columns: {trip_bid_df.columns.tolist()}", 'name': name, 'upazila': upazila})
    
    bid_phone_col = possible_bid_cols[0]
    confirmed_phone_col = possible_confirmed_cols[0] if possible_confirmed_cols else None
    
    print(f"\nSample {bid_phone_col} before cleaning: {trip_bid_df[bid_phone_col].head(3).tolist()}")
    trip_bid_df['bid_driver_phone_no'] = trip_bid_df[bid_phone_col].apply(clean_phone_number)
    trip_bid_df['confirmed_driver_phone_no'] = trip_bid_df[confirmed_phone_col].apply(clean_phone_number) if confirmed_phone_col else ''
    print(f"Sample bid_driver_phone_no after cleaning: {trip_bid_df['bid_driver_phone_no'].head(3).tolist()}")
    print(f"Bid phones with valid data: {trip_bid_df['bid_driver_phone_no'].ne('').sum()} / {len(trip_bid_df)}")

    # === DIAGNOSTIC ===
    trip_phones = set(trip_bid_df['bid_driver_phone_no'].dropna().unique())
    driver_phones = set(driver_loc_df['mobile'].dropna().unique())
    overlap = trip_phones.intersection(driver_phones)
    print(f"\n=== PHONE NUMBER DIAGNOSTIC ===")
    print(f"Unique bid phone numbers: {len(trip_phones)}")
    print(f"Unique driver phone numbers: {len(driver_phones)}")
    print(f"Phone numbers in both datasets: {len(overlap)}")
    print(f"Match rate: {len(overlap)/len(trip_phones)*100:.1f}%")

    # === Merge Trip+Bid with Driver+Location ON BID_DRIVER_PHONE_NO ===
    print("\n=== PERFORMING MERGE ===")
    combined_df = pd.merge(trip_bid_df, driver_loc_df, left_on='bid_driver_phone_no', right_on='mobile', how='left')
    print(f"Combined merge: {len(combined_df)} rows")

    # === Check and filter missing coordinates ===
    missing_coords = combined_df[combined_df['driver_lat'].isnull() | combined_df['driver_long'].isnull()]
    print(f"\n=== MERGE RESULTS ===")
    print(f"Trips with missing driver coordinates: {len(missing_coords)}")
    print(f"Match rate: {(1 - len(missing_coords)/len(combined_df))*100:.1f}%")
    
    before_count = len(combined_df)
    combined_df = combined_df[combined_df['driver_lat'].notnull() & combined_df['driver_long'].notnull()].copy()
    print(f"After filtering coords: {len(combined_df)} rows (removed {before_count - len(combined_df)})")

    # === Ensure coordinate columns exist ===
    for col in ['pickup_lat', 'pickup_long', 'dropoff_lat', 'dropoff_long']:
        if col not in combined_df.columns:
            combined_df[col] = None

    # === Load loc.json and map divisions ===
    loc_file_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'loc.json')
    if os.path.exists(loc_file_path):
        print(f"\nLoading loc.json from: {loc_file_path}")
        with open(loc_file_path, 'r', encoding='utf-8') as f:
            geojson = json.load(f)

        features = []
        idx = index.Index()
        for pos, feature in enumerate(geojson.get('features', [])):
            geom = shape(feature['geometry'])
            features.append((geom, feature.get('properties', {})))
            idx.insert(pos, geom.bounds)

        print(f"Loaded {len(features)} geographic features")

        def get_driver_admin_info(lon, lat):
            if pd.isna(lon) or pd.isna(lat):
                return {"division": "", "district": "", "upazila": "", "union": ""}
            try:
                point = Point(float(lon), float(lat))
                for pos in idx.intersection((point.x, point.y, point.x, point.y)):
                    geom, props = features[pos]
                    if geom.contains(point):
                        return {"division": props.get("NAME_1", ""), "district": props.get("NAME_2", ""), "upazila": props.get("NAME_3", ""), "union": props.get("NAME_4", "")}
            except:
                pass
            return {"division": "", "district": "", "upazila": "", "union": ""}

        def get_division(lon, lat):
            if pd.isna(lon) or pd.isna(lat):
                return ''
            try:
                point = Point(float(lon), float(lat))
                for pos in idx.intersection((point.x, point.y, point.x, point.y)):
                    geom, props = features[pos]
                    if geom.contains(point):
                        return props.get("NAME_1", "")
            except:
                pass
            return ''

        print("Mapping pickup divisions...")
        combined_df['pickup_division'] = combined_df.apply(lambda r: get_division(r['pickup_long'], r['pickup_lat']), axis=1)
        print("Mapping dropoff divisions...")
        combined_df['dropoff_division'] = combined_df.apply(lambda r: get_division(r['dropoff_long'], r['dropoff_lat']), axis=1)
    else:
        print(f"WARNING: loc.json not found at {loc_file_path}")
        combined_df['pickup_division'] = ''
        combined_df['dropoff_division'] = ''

    # === Remove rows with missing divisions ===
    before_count = len(combined_df)
    print(f"\n=== CHECKING DIVISIONS BEFORE FILTERING ===")
    print(f"Rows with empty pickup_division: {combined_df['pickup_division'].astype(str).str.strip().eq('').sum()}")
    print(f"Rows with null pickup_division: {combined_df['pickup_division'].isnull().sum()}")
    print(f"Rows with empty dropoff_division: {combined_df['dropoff_division'].astype(str).str.strip().eq('').sum()}")
    print(f"Rows with null dropoff_division: {combined_df['dropoff_division'].isnull().sum()}")
    
    combined_df = combined_df[
        combined_df['pickup_division'].notnull() & combined_df['pickup_division'].astype(str).str.strip().ne('') &
        combined_df['dropoff_division'].notnull() & combined_df['dropoff_division'].astype(str).str.strip().ne('')
    ].copy()
    print(f"After filtering divisions: {len(combined_df)} rows (removed {before_count - len(combined_df)})")

    # === total_km, route, km_scale ===
    if 'total_km' in combined_df.columns:
        combined_df['total_km'] = pd.to_numeric(combined_df['total_km'], errors='coerce')
    else:
        combined_df['total_km'] = None

    combined_df['route'] = combined_df['pickup_division'].astype(str) + ">" + combined_df['dropoff_division'].astype(str)

    def km_to_scale(km):
        if pd.isna(km):
            return ''
        try:
            km = float(km)
            start = int((km // 50) * 50)
            end = start + 49
            return f"{start}-{end}"
        except:
            return ''

    combined_df['km_scale'] = combined_df['total_km'].apply(km_to_scale)

    # === route_type ===
    def get_route_type(pickup, dropoff):
        p, d = str(pickup), str(dropoff)
        green_divisions = ['Dhaka', 'Chittagong', 'Sylhet', 'Mymensingh']
        red_divisions = ['Khulna', 'Barisal', 'Dhaka(Padma Bridge)']
        yellow_divisions = ['Rajshahi', 'Rangpur']

        if p in red_divisions and d in red_divisions:
            return 'green'
        elif (p in yellow_divisions and d in red_divisions) or (p in red_divisions and d in yellow_divisions):
            return 'dark_red'
        elif p in yellow_divisions and d in yellow_divisions:
            return 'green'
        elif (p in red_divisions and d in green_divisions) or (p in green_divisions and d in red_divisions):
            return 'red'
        elif p in green_divisions and d in green_divisions:
            return 'green'
        else:
            return 'green'

    combined_df['route_type'] = combined_df.apply(lambda r: get_route_type(r['pickup_division'], r['dropoff_division']), axis=1)

    # === SFQ processing ===
    print("\nProcessing SFQ dataframe...")
    sfq_df['pickup_division'] = sfq_df.apply(lambda r: get_division(r['pickup_long'], r['pickup_lat']), axis=1)
    sfq_df['dropoff_division'] = sfq_df.apply(lambda r: get_division(r['dropoff_long'], r['dropoff_lat']), axis=1)
    sfq_df['route_type'] = sfq_df.apply(lambda r: get_route_type(r['pickup_division'], r['dropoff_division']), axis=1)
    sfq_df['km_scale'] = sfq_df['total_km'].apply(km_to_scale)

    # === Admin fields ===
    def ensure_admin_fields(admin_dict):
        return {"division": admin_dict.get("division", ""), "district": admin_dict.get("district", ""), "upazila": admin_dict.get("upazila", ""), "union": admin_dict.get("union", "")}

    pickup_admin = combined_df.apply(lambda r: ensure_admin_fields(get_driver_admin_info(r['pickup_long'], r['pickup_lat'])), axis=1)
    combined_df['pickup_division'] = pickup_admin.apply(lambda x: x['division'])
    combined_df['pickup_district'] = pickup_admin.apply(lambda x: x['district'])
    combined_df['pickup_upazila'] = pickup_admin.apply(lambda x: x['upazila'])
    combined_df['pickup_union'] = pickup_admin.apply(lambda x: x['union'])

    dropoff_admin = combined_df.apply(lambda r: ensure_admin_fields(get_driver_admin_info(r['dropoff_long'], r['dropoff_lat'])), axis=1)
    combined_df['dropoff_division'] = dropoff_admin.apply(lambda x: x['division'])
    combined_df['dropoff_district'] = dropoff_admin.apply(lambda x: x['district'])
    combined_df['dropoff_upazila'] = dropoff_admin.apply(lambda x: x['upazila'])
    combined_df['dropoff_union'] = dropoff_admin.apply(lambda x: x['union'])

    # === DETAILED LOGGING FOR MIRPUR ===
    print("\n=== CHECKING MIRPUR DATA BEFORE FILTERING ===")
    mirpur_check = combined_df[combined_df['pickup_upazila'].astype(str).str.lower() == 'mirpur']
    print(f"Mirpur trips before location filter: {len(mirpur_check)}")
    if len(mirpur_check) > 0:
        print("Sample Mirpur data:")
        print(mirpur_check[['booking_id', 'pickup_division', 'pickup_district', 'pickup_upazila']].head(3))
        print("\nUnique values in pickup_division:", combined_df['pickup_division'].unique()[:10])
        print("Unique values in pickup_district:", combined_df['pickup_district'].unique()[:10])
        print("Unique values in pickup_upazila:", combined_df['pickup_upazila'].unique()[:10])

    # === Filter by URL parameters ===
    division_param = request.GET.get('division', division).strip().lower()
    district_param = request.GET.get('district', district).strip().lower()
    upazila_param = request.GET.get('upazila', upazila).strip().lower()

    print(f"\n=== FILTERING PARAMETERS ===")
    print(f"Looking for - division: '{division_param}', district: '{district_param}', upazila: '{upazila_param}'")

    if all(col in combined_df.columns for col in ['pickup_division', 'pickup_district', 'pickup_upazila']):
        before_count = len(combined_df)
        
        # Check each filter separately
        div_match = combined_df['pickup_division'].astype(str).str.lower() == division_param
        dist_match = combined_df['pickup_district'].astype(str).str.lower() == district_param
        upaz_match = combined_df['pickup_upazila'].astype(str).str.lower() == upazila_param
        
        print(f"Rows matching division '{division_param}': {div_match.sum()}")
        print(f"Rows matching district '{district_param}': {dist_match.sum()}")
        print(f"Rows matching upazila '{upazila_param}': {upaz_match.sum()}")
        print(f"Rows matching all three: {(div_match & dist_match & upaz_match).sum()}")
        
        combined_df = combined_df[div_match & dist_match & upaz_match].copy()
        print(f"After location filtering: {len(combined_df)} rows (removed {before_count - len(combined_df)})")

    if len(combined_df) == 0:
        print("WARNING: No data after filtering!")
        return render(request, 'tripdata/report.html', {'error': f"No trips found for Division: {division_param}, District: {district_param}, Upazila: {upazila_param}", 'report_json': '[]', 'name': name, 'upazila': upazila})

    # === SFQ grouping ===
    scale_order = ['0-49','50-99','100-149','150-199','200-249','250-299','300-349','350-399','400-449','450-499','500-549']
    sfq_group = sfq_df.groupby(['route_type','car_type','km_scale'], as_index=False).agg(avg_per_km_driver_fare_confirmed=('per_km_bid_fare', 'mean'))

    complete_rows = []
    car_types = sfq_group['car_type'].unique()
    route_types = ['green','red','yellow','dark_red']
    for rt in route_types:
        for ct in car_types:
            green_fares = sfq_group[(sfq_group['route_type']=='green') & (sfq_group['car_type']==ct)]
            if green_fares.empty:
                continue
            last_fare = None
            for scale in scale_order:
                row = green_fares[green_fares['km_scale']==scale]
                if not row.empty:
                    last_fare = row['avg_per_km_driver_fare_confirmed'].values[0]
                complete_rows.append({'route_type': rt, 'car_type': ct, 'km_scale': scale, 'avg_per_km_driver_fare_confirmed': last_fare})

    sfq_group = pd.DataFrame(complete_rows)
    print(f"SFQ group created with {len(sfq_group)} rows")

    combined_df = pd.merge(combined_df, sfq_group, on=['route_type', 'car_type', 'km_scale'], how='left')
    print(f"After SFQ merge: {len(combined_df)} rows")

    # === Filter for driver_fare_y ===
    if 'driver_fare_y' in combined_df.columns:
        before_count = len(combined_df)
        print(f"\n=== CHECKING driver_fare_y ===")
        print(f"Rows with null driver_fare_y: {combined_df['driver_fare_y'].isnull().sum()}")
        print(f"Rows with empty driver_fare_y: {(combined_df['driver_fare_y'] == '').sum()}")
        
        combined_df = combined_df[combined_df['driver_fare_y'].notnull() & (combined_df['driver_fare_y'] != '')].copy()
        print(f"After filtering driver_fare_y: {len(combined_df)} rows (removed {before_count - len(combined_df)})")
    else:
        print("WARNING: driver_fare_y column not found!")

    # === Bid fare per km ===
    fare_col = 'driver_fare_y' if 'driver_fare_y' in combined_df.columns else 'driver_fare'
    combined_df['bid_per_km_fare'] = combined_df.apply(
        lambda r: float(r[fare_col]) / float(r['total_km']) if pd.notnull(r.get(fare_col)) and pd.notnull(r.get('total_km')) and float(r['total_km']) > 0 else None, axis=1)

    # === Driver admin levels ===
    print("Mapping driver admin levels...")
    driver_admin = combined_df.apply(lambda r: get_driver_admin_info(r['driver_long'], r['driver_lat']), axis=1)
    combined_df['driver_division'] = driver_admin.apply(lambda x: x['division'])
    combined_df['driver_district'] = driver_admin.apply(lambda x: x['district'])
    combined_df['driver_upazila'] = driver_admin.apply(lambda x: x['upazila'])
    combined_df['driver_union'] = driver_admin.apply(lambda x: x['union'])

    # === Bid time calculations ===
    combined_df['bid_time'] = pd.to_datetime(combined_df['bid_time'], errors='coerce')
    combined_df['created_at'] = pd.to_datetime(combined_df['created_at'], errors='coerce')
    combined_df['bid_minute'] = (combined_df['bid_time'] - combined_df['created_at']).dt.total_seconds() / 60
    combined_df['bid_minute'] = combined_df['bid_minute'].apply(lambda x: int(round(x)) if pd.notnull(x) else 0)
    combined_df['5_minutes_bid'] = combined_df['bid_minute'].apply(lambda x: 1 if pd.notnull(x) and x < 6 else 0)

    # === Adjusted fare algorithm ===
    fixed_costs = {
        'green': {'sedan': 0, 'sedan premium':0, 'noah':0, 'hiace':0},
        'red': {'sedan': 1100, 'sedan premium':1300, 'noah':1400, 'hiace':2200},
        'yellow': {'sedan': 700, 'sedan premium':750, 'noah':950, 'hiace':1050},
        'dark_red': {'sedan': 300, 'sedan premium':350, 'noah':375, 'hiace':425}
    }

    def compute_adjusted(row):
        try:
            fare = float(row['avg_per_km_driver_fare_confirmed']) if pd.notnull(row['avg_per_km_driver_fare_confirmed']) else 0
            rt = str(row['route_type'])
            car_type_key = str(row['car_type']).lower()
            fixed = fixed_costs.get(rt, {}).get(car_type_key, 0)
            total_km = float(row['total_km']) if pd.notnull(row['total_km']) else 0
            if total_km > 0:
                return fare + (fixed / total_km)
            return fare
        except (ValueError, TypeError) as e:
            print(f"Error in compute_adjusted: {e}")
            return 0

    combined_df['adjusted_avg_per_km'] = combined_df.apply(compute_adjusted, axis=1)

    def compare_fares(row):
        try:
            bid_fare = float(row['bid_per_km_fare'])
            adjusted_avg_per_km = float(row['adjusted_avg_per_km'])
            return 1 if bid_fare < adjusted_avg_per_km else 0
        except Exception:
            return 0

    combined_df['is_below_sfq'] = combined_df.apply(compare_fares, axis=1)

    # === Populate confirmed_driver_phone_no for compatibility ===
    if 'confirmed_driver_phone_no' not in combined_df.columns:
        combined_df['confirmed_driver_phone_no'] = combined_df['bid_driver_phone_no']

    # === Final DataFrame ===
    final_cols = ['booking_id','created_at','car_type','route','pickup_division','dropoff_division','5_minutes_bid','km_scale','total_km',
                  'avg_per_km_driver_fare_confirmed','adjusted_avg_per_km','bid_per_km_fare','is_below_sfq','bid_driver_phone_no','confirmed_driver_phone_no',
                  'driver_lat','hours_slot','driver_long','bid_time','pickup_district','pickup_upazila','dropoff_district','dropoff_upazila',
                  'driver_division','driver_district','driver_upazila','driver_union','route_type','bid_minute']

    for c in final_cols:
        if c not in combined_df.columns:
            combined_df[c] = None

    final_df = combined_df[final_cols].copy().fillna('').astype(str)
    final_df['bid_driver_phone_no'] = final_df['bid_driver_phone_no'].apply(clean_phone_number)
    final_df['confirmed_driver_phone_no'] = final_df['confirmed_driver_phone_no'].apply(clean_phone_number)
    final_df['driver_phone_no'] = final_df['bid_driver_phone_no']

    # Assuming 'created_at' is a datetime column in final_df
    final_df['created_at_hour_slot'] = pd.to_datetime(final_df['created_at'])
    

    # Extracting only the hour and converting it to a string
    final_df['hour_slot'] = final_df['created_at_hour_slot'].dt.hour.astype(str)
    final_df = final_df.drop(columns=['created_at_hour_slot'])
    for col in ['avg_per_km_driver_fare_confirmed', 'adjusted_avg_per_km', 'bid_per_km_fare']:
        if col in final_df.columns:
            final_df[col] = final_df[col].apply(lambda x: int(round(float(x))) if x not in [None, ''] else 0)

    print(f"Final dataset: {len(final_df)} rows")

    # === Mirpur diagnostics ===
    valid_driver_phones = set(driver_loc_df['mobile'].astype(str).str.strip())
    print(f"\nTotal drivers in driver_loc_df: {len(valid_driver_phones)}")

    # --- After cleaning Trip Data ---
    mirpur_trips_trip_df = trip_df.copy()
    mirpur_trips_trip_df['pickup_upazila'] = mirpur_trips_trip_df.apply(
        lambda r: ensure_admin_fields(get_driver_admin_info(r.get('pickup_long'), r.get('pickup_lat')))['upazila'], axis=1)
    mirpur_trips_trip_df['pickup_upazila_clean'] = mirpur_trips_trip_df['pickup_upazila'].astype(str).str.strip().str.lower()
    trip_mirpur_count = mirpur_trips_trip_df[mirpur_trips_trip_df['pickup_upazila_clean']=='mirpur'].shape[0]
    print(f"[Trip DF] Mirpur trips (before merges): {trip_mirpur_count}")

    # --- After merging Trip+Bid ---
    mirpur_trips_trip_bid_df = trip_bid_df.copy()
    mirpur_trips_trip_bid_df['pickup_upazila'] = mirpur_trips_trip_bid_df.apply(
        lambda r: ensure_admin_fields(get_driver_admin_info(r.get('pickup_long'), r.get('pickup_lat')))['upazila'], axis=1)
    mirpur_trips_trip_bid_df['pickup_upazila_clean'] = mirpur_trips_trip_bid_df['pickup_upazila'].astype(str).str.strip().str.lower()
    trip_bid_mirpur_count = mirpur_trips_trip_bid_df[mirpur_trips_trip_bid_df['pickup_upazila_clean']=='mirpur'].shape[0]
    print(f"[Trip+Bid DF] Mirpur trips: {trip_bid_mirpur_count}")

    # --- After merging with Driver+Location (combined_df) ---
    mirpur_trips_combined = combined_df.copy()
    if 'pickup_upazila' not in mirpur_trips_combined.columns:
        mirpur_trips_combined['pickup_upazila'] = mirpur_trips_combined.apply(
            lambda r: ensure_admin_fields(get_driver_admin_info(r.get('pickup_long'), r.get('pickup_lat')))['upazila'], axis=1)
    mirpur_trips_combined['pickup_upazila_clean'] = mirpur_trips_combined['pickup_upazila'].astype(str).str.strip().str.lower()
    mirpur_trips_combined['driver_phone_clean'] = mirpur_trips_combined['bid_driver_phone_no'].astype(str).str.strip()
    mirpur_trips_combined['is_valid_driver'] = mirpur_trips_combined['driver_phone_clean'].isin(valid_driver_phones)
    
    mirpur_valid = mirpur_trips_combined[(mirpur_trips_combined['pickup_upazila_clean'] == 'mirpur') & (mirpur_trips_combined['is_valid_driver'])]
    mirpur_invalid = mirpur_trips_combined[(mirpur_trips_combined['pickup_upazila_clean'] == 'mirpur') & (~mirpur_trips_combined['is_valid_driver'])]
    
    print(f"[Combined DF] Mirpur trips with valid drivers: {len(mirpur_valid)}")
    print(f"[Combined DF] Mirpur trips with invalid drivers: {len(mirpur_invalid)}")
    print(f"Drivers with missing coords: {driver_loc_df[driver_loc_df['driver_lat'].isna() | driver_loc_df['driver_long'].isna()].shape[0]}")

    # === Convert to JSON ===
    report_array = final_df.to_dict(orient='records')
    report_json = json.dumps(report_array, ensure_ascii=False)
    print(f"\n=== END algorithm_report_view === Returning {len(report_array)} records")


    # ==============================================================
    # 📊 MOBILE NUMBER FORMAT CHECK — combined_df & final_df
    # ==============================================================

    print("\n================= MOBILE NUMBER FORMAT CHECK: combined_df =================")

    # --- Combined_df: Bid driver phone numbers ---
    if 'bid_driver_phone_no' in combined_df.columns:
        bid_unique = combined_df['bid_driver_phone_no'].dropna().astype(str).unique()
        print("Sample bid_driver_phone_no (combined_df):", bid_unique[:10])
        print(f"Unique bid_driver_phone_no count: {len(bid_unique)}")
    else:
        print("❌ Column 'bid_driver_phone_no' not found in combined_df")

    # --- Combined_df: Confirmed driver phone numbers ---
    if 'confirmed_driver_phone_no' in combined_df.columns:
        confirmed_unique = combined_df['confirmed_driver_phone_no'].dropna().astype(str).unique()
        print("Sample confirmed_driver_phone_no (combined_df):", confirmed_unique[:10])
        print(f"Unique confirmed_driver_phone_no count: {len(confirmed_unique)}")
    else:
        print("❌ Column 'confirmed_driver_phone_no' not found in combined_df")

    # --- Overlap check ---
    if 'bid_driver_phone_no' in combined_df.columns and 'confirmed_driver_phone_no' in combined_df.columns:
        overlap = combined_df['bid_driver_phone_no'].isin(combined_df['confirmed_driver_phone_no']).sum()
        print(f"🔁 Overlap between bid and confirmed driver phone numbers (combined_df): {overlap} rows match")

    # --- Generic driver_phone_no column (if present) ---
    if 'driver_phone_no' in combined_df.columns:
        generic_unique = combined_df['driver_phone_no'].dropna().astype(str).unique()
        print("Sample driver_phone_no (combined_df):", generic_unique[:10])
        print(f"Unique driver_phone_no count: {len(generic_unique)}")

    print("\n================= MOBILE NUMBER FORMAT CHECK: final_df =================")

    # --- Final_df: Bid driver phone numbers ---
    if 'bid_driver_phone_no' in final_df.columns:
        bid_final_unique = final_df['bid_driver_phone_no'].dropna().astype(str).unique()
        print("Sample bid_driver_phone_no (final_df):", bid_final_unique[:10])
        print(f"Unique bid_driver_phone_no count: {len(bid_final_unique)}")
    else:
        print("❌ Column 'bid_driver_phone_no' not found in final_df")

    # --- Final_df: Confirmed driver phone numbers ---
    if 'confirmed_driver_phone_no' in final_df.columns:
        confirmed_final_unique = final_df['confirmed_driver_phone_no'].dropna().astype(str).unique()
        print("Sample confirmed_driver_phone_no (final_df):", confirmed_final_unique[:10])
        print(f"Unique confirmed_driver_phone_no count: {len(confirmed_final_unique)}")
    else:
        print("❌ Column 'confirmed_driver_phone_no' not found in final_df")

    # --- Overlap check ---
    if 'bid_driver_phone_no' in final_df.columns and 'confirmed_driver_phone_no' in final_df.columns:
        overlap_final = final_df['bid_driver_phone_no'].isin(final_df['confirmed_driver_phone_no']).sum()
        print(f"🔁 Overlap between bid and confirmed driver phone numbers (final_df): {overlap_final} rows match")

    # --- Generic driver_phone_no column (if present) ---
    if 'driver_phone_no' in final_df.columns:
        generic_final_unique = final_df['driver_phone_no'].dropna().astype(str).unique()
        print("Sample driver_phone_no (final_df):", generic_final_unique[:10])
        print(f"Unique driver_phone_no count: {len(generic_final_unique)}")

    # --- Cross-check across data sources (optional but helpful) ---
    print("\n================= PHONE FORMAT CROSS-SOURCE SUMMARY =================")
    try:
        print("Driver list (driver_loc_df.mobile_clean) sample:", driver_loc_df['mobile_clean'].dropna().astype(str).unique()[:5])
        print("Trip/Bid (trip_bid_df.bid_driver_phone_no) sample:", trip_bid_df['bid_driver_phone_no'].dropna().astype(str).unique()[:5])
        print("Combined (combined_df.bid_driver_phone_no) sample:", combined_df['bid_driver_phone_no'].dropna().astype(str).unique()[:5])
        print("Final (final_df.driver_phone_no) sample:", final_df['driver_phone_no'].dropna().astype(str).unique()[:5])
    except Exception as e:
        print("⚠️ Error printing cross-source phone samples:", e)
    print("=====================================================================\n")


    return render(request, 'tripdata/report.html', {'report_json': report_json, 'name': name, 'upazila': upazila})
    