import json
import pandas as pd
from django.shortcuts import render, redirect
from .models import TripDataUpload, KpiDataUpload
from django.db.models.functions import TruncDate
from datetime import datetime
from django.contrib.auth import authenticate, login
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth import logout
from django.contrib.auth.decorators import login_required
import os, json
from shapely.geometry import shape, Point
from rtree import index
from tqdm import tqdm
import pandas as pd
from django.conf import settings

from django.db.models import Q
from django.core.paginator import Paginator
import numpy as np



def login_view(request):
    if request.method == "POST":
        form = AuthenticationForm(request, data=request.POST)
        if form.is_valid():
            # Authenticate and log in the user
            user = form.get_user()
            login(request, user)
            return redirect('report_list')  # Redirect after login
    else:
        form = AuthenticationForm()
    return render(request, 'login_user.html', {'form': form})

@login_required
def logout_view(request):
    logout(request)  # Log the user out
    return redirect('login_view')  # Redirect to login page after logout

@login_required(login_url="/accounts/login/")
def report_list(request):
    
    unique_dates = TripDataUpload.objects.annotate(uploaded_at_date=TruncDate('uploaded_at')) \
                                     .values('uploaded_at_date') \
                                     .distinct()
    return render(request, 'home.html', {'unique_dates':unique_dates})


from django.contrib.auth.decorators import login_required
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.db.models import Q
from datetime import datetime
from .models import TripDataUpload   # adjust if needed


@login_required
def trip_report(request, uploaded_at):
    # Convert 'Oct. 16, 2025' to a date object
    uploaded_at_date = datetime.strptime(uploaded_at, '%b. %d, %Y').date()

    # Show ONLY reports where file_type = 'trip'
    report_list = (
        TripDataUpload.objects
        .annotate(uploaded_at_date=TruncDate('uploaded_at'))
        .filter(uploaded_at_date=uploaded_at_date)
        .filter(file_type="trip")          # ← 🔥 ONLY TRIP REPORTS
        .distinct()
    )

    return render(request, 'report_name.html', {
        'report_list': report_list,
        'uploaded_at': uploaded_at
    })


@login_required
def daily_report_view(request, name):

    # Load files
    trip_file = TripDataUpload.objects.filter(file_type='trip', name=name).first()
    testdata_file = TripDataUpload.objects.filter(file_type='testdata').order_by('-uploaded_at').first()

    if not trip_file or not testdata_file:
        return render(request, 'tripdata/daily_report.html', {
            'error': 'Please upload both Trip and TestData files first.'
        })

    trip_cols = [
        'customer_phone_no', 'fare', 'trip_status', 'cancelled_by',
        'created_at', 'car_type_y', 'no_of_bids','car_type',
        'customer_created_at', 'customer_no_of_trips', 'pickup_div',
        'pickup_lat', 'pickup_long', 'promo_code', 'cancelled_at'  # ✅ Added coordinate columns for mapping
    ]
    testdata_cols = ['Testing Number']

    # ✅ Read only needed columns efficiently
    trip_df = pd.read_excel(trip_file.file.path, usecols=lambda x: x in trip_cols, engine='openpyxl')
    testdata_df = pd.read_excel(testdata_file.file.path, usecols=lambda x: x in testdata_cols, engine='openpyxl')

    # ✅ Clean phone numbers using vectorized replace
    trip_df['clean_phone'] = (
        trip_df['customer_phone_no'].astype(str)
        .str.replace(r'\s+', '', regex=True)
        .str.lstrip('0')
    )
    test_numbers = set(
        testdata_df['Testing Number'].astype(str)
        .str.replace(r'\s+', '', regex=True)
        .str.lstrip('0')
        .values
    )
    trip_df = trip_df[~trip_df['clean_phone'].isin(test_numbers)]

    # ✅ Vectorized datetime parsing
    trip_df['created_at'] = pd.to_datetime(trip_df['created_at'], errors='coerce')
    trip_df = trip_df.dropna(subset=['created_at'])
    trip_df['date'] = trip_df['created_at'].dt.date
    trip_df['weekday'] = trip_df['created_at'].dt.strftime('%A')

    # --- NEW GEOJSON MAPPING SECTION ---


    # Load GeoJSON (loc.json)
    loc_file_path = os.path.join(settings.BASE_DIR, 'loc.json')
    if not os.path.exists(loc_file_path):
        return render(request, 'tripdata/daily_report.html', {
            'error': 'loc.json not found. Please add it in BASE_DIR.'
        })

    with open(loc_file_path, 'r', encoding='utf-8') as f:
        geojson = json.load(f)

    # Build spatial index
    features = []
    idx = index.Index()
    for pos, feature in enumerate(geojson.get('features', [])):
        geom = shape(feature['geometry'])
        features.append((geom, feature.get('properties', {})))
        idx.insert(pos, geom.bounds)

    def find_admin_info(lon, lat):
        if pd.isna(lon) or pd.isna(lat):
            return {"division": "", "district": "", "upazila": "", "union": ""}
        point = Point(float(lon), float(lat))
        for pos in idx.intersection((point.x, point.y, point.x, point.y)):
            geom, props = features[pos]
            if geom.contains(point):
                return {
                    "division": props.get("NAME_1", ""),
                    "district": props.get("NAME_2", ""),
                    "upazila": props.get("NAME_3", ""),
                    "union": props.get("NAME_4", "")
                }
        return {"division": "", "district": "", "upazila": "", "union": ""}

    # Map pickup coordinates to location
    mapped_rows = []
    for _, row in tqdm(trip_df.iterrows(), total=len(trip_df), desc="Mapping upazila"):
        lat, lon = row.get('pickup_lat'), row.get('pickup_long')
        loc = find_admin_info(lon, lat)
        row_dict = row.to_dict()
        row_dict['division_name'] = loc['division']
        row_dict['district_name'] = loc['district']
        row_dict['upazila_name'] = loc['upazila']
        row_dict['union_name'] = loc['union']
        row_dict['pickup_div'] = loc['division'] or row_dict.get('pickup_div', 'Unknown')  # ✅ fill pickup_div
        mapped_rows.append(row_dict)

    if not mapped_rows:
        return render(request, 'tripdata/daily_report.html', {
            'error': 'No matching non-confirmed live trips found.'
        })

    trip_df = pd.DataFrame(mapped_rows)
    # --- END GEOJSON MAPPING SECTION ---
    print(trip_df.columns.tolist())

    # Clean strings
    trip_df['car_type'] = trip_df['car_type'].astype(str).replace(['nan', 'None'], 'Unknown').fillna('Unknown')
    trip_df['pickup_div'] = trip_df['pickup_div'].astype(str).replace(['nan', 'None'], 'Unknown').fillna('Unknown')

    car_types = sorted(trip_df['car_type'].unique())
    car_types_with_all = ['All'] + car_types
    pickup_divs = sorted(trip_df['pickup_div'].unique())
    pickup_divs_with_all = ['All'] + pickup_divs

    # ✅ Vectorized numeric conversions
    trip_df['no_of_bids'] = pd.to_numeric(trip_df['no_of_bids'], errors='coerce')
    trip_df['is_zero_bid'] = trip_df['no_of_bids'].fillna(0).eq(0)

    # ✅ Vectorized bid range categories
    trip_df['bid_range'] = pd.cut(
        trip_df['no_of_bids'],
        bins=[-1, 0, 5, 10, float('inf')],
        labels=['Zero Bid', '2-5 Bid', '6-10 Bid', '10+ Bid']
    )

    # ✅ Vectorized customer classification
    trip_df['customer_created_at'] = pd.to_datetime(trip_df['customer_created_at'], errors='coerce')
    trip_df['days_since_signup'] = (trip_df['created_at'] - trip_df['customer_created_at']).dt.days
    trip_df['customer_age_type'] = pd.Series(
        pd.cut(trip_df['days_since_signup'], bins=[-float('inf'), 30, float('inf')], labels=['New', 'Old'])
    ).fillna('Old')

    trip_df['repeat_type'] = trip_df['customer_no_of_trips'].apply(
        lambda x: 'Repeat' if pd.notna(x) and str(x).strip() not in ['', '0', 'nan'] else 'Non-Repeat'
    )

    # ✅ Precompute boolean masks to avoid recomputation inside loops
    fare_notna = trip_df['fare'].notna()
    cancelled_mask = trip_df['trip_status'] == 'Cancelled'
    trip_confirmed_mask = trip_df['trip_status'] == 'Trip Confirmed'

    # ✅ Group once
    grouped = trip_df.groupby('date', sort=True)

    def pct(val, parent):
        return f"{(val / parent * 100):.0f}%" if parent else "0%"

    totals_acc = {k: 0 for k in [
        'total', 'confirmed', 'non_confirmed', 'trip_still_confirmed',
        'completed', 'cancelled', 'cancelled_by_customer', 'cancelled_by_driver', 'zero_bid',
        'bid_2_5', 'bid_6_10', 'bid_10_plus'
    ]}

    # ✅ Predefine arrays
    dates, totalTrips, confirmedTrips, nonConfirmedTrips, completedTrips, cancelledTrips, zeroBidTrips = [], [], [], [], [], [], []
    bid2_5Trips, bid6_10Trips, bid10PlusTrips, newCustomerTrips, oldCustomerTrips, repeatTrips, nonRepeatTrips = [], [], [], [], [], [], []

    # ✅ Predefine breakdown structure (unchanged)
    metrics = ['total', 'confirmed', 'non_confirmed', 'completed', 'cancelled_from_confirmed', 'zero_bid', 'bid_2_5', 'bid_6_10', 'bid_10_plus']
    age_keys, repeat_keys = ['All', 'New', 'Old'], ['All', 'Repeat', 'Non-Repeat']
    breakdown = {
        m: {
            ct: {
                ak: {
                    rk: {pdv: [] for pdv in pickup_divs_with_all}
                    for rk in repeat_keys
                }
                for ak in age_keys
            }
            for ct in car_types_with_all
        }
        for m in metrics
    }

    # ✅ Compute all key metrics vectorized
    for day, group in grouped:
        weekday = group['weekday'].iloc[0]
        date_label = f"{weekday}, {day.strftime('%d %b %Y')}"
        dates.append(date_label)

        total = len(group)
        confirmed = group['fare'].notna().sum()
        non_confirmed = total - confirmed
        completed = ((group['fare'].notna()) & (~group['trip_status'].isin(['Trip Confirmed', 'Cancelled']))).sum()
        cancelled_from_confirmed = ((group['fare'].notna()) & (group['trip_status'] == 'Cancelled')).sum()
        zero_bid = group['is_zero_bid'].sum()
        bid_2_5 = ((group['no_of_bids'] >= 2) & (group['no_of_bids'] <= 5)).sum()
        bid_6_10 = ((group['no_of_bids'] >= 6) & (group['no_of_bids'] <= 10)).sum()
        bid_10_plus = (group['no_of_bids'] > 10).sum()

        totalTrips.append(total)
        confirmedTrips.append(confirmed)
        nonConfirmedTrips.append(non_confirmed)
        completedTrips.append(completed)
        cancelledTrips.append(cancelled_from_confirmed)
        zeroBidTrips.append(zero_bid)
        bid2_5Trips.append(bid_2_5)
        bid6_10Trips.append(bid_6_10)
        bid10PlusTrips.append(bid_10_plus)
        newCustomerTrips.append((group['customer_age_type'] == 'New').sum())
        oldCustomerTrips.append((group['customer_age_type'] == 'Old').sum())
        repeatTrips.append((group['repeat_type'] == 'Repeat').sum())
        nonRepeatTrips.append((group['repeat_type'] == 'Non-Repeat').sum())

        totals_acc['total'] += total
        totals_acc['confirmed'] += confirmed
        totals_acc['non_confirmed'] += non_confirmed
        totals_acc['completed'] += completed
        totals_acc['cancelled'] += cancelled_from_confirmed
        totals_acc['zero_bid'] += zero_bid
        totals_acc['bid_2_5'] += bid_2_5
        totals_acc['bid_6_10'] += bid_6_10
        totals_acc['bid_10_plus'] += bid_10_plus

        for ct in car_types_with_all:
            base_ct = group if ct == 'All' else group[group['car_type'] == ct]
            for ak in age_keys:
                base_age = base_ct if ak == 'All' else base_ct[base_ct['customer_age_type'] == ak]
                for rk in repeat_keys:
                    base_repeat = base_age if rk == 'All' else base_age[base_age['repeat_type'] == rk]
                    for pdv in pickup_divs_with_all:
                        final_group = base_repeat if pdv == 'All' else base_repeat[base_repeat['pickup_div'] == pdv]
                        if final_group.empty:
                            vals = [0]*9
                        else:
                            vals = [
                                len(final_group),
                                final_group['fare'].notna().sum(),
                                len(final_group) - final_group['fare'].notna().sum(),
                                ((final_group['fare'].notna()) & (~final_group['trip_status'].isin(['Trip Confirmed', 'Cancelled']))).sum(),
                                ((final_group['fare'].notna()) & (final_group['trip_status'] == 'Cancelled')).sum(),
                                final_group['is_zero_bid'].sum(),
                                ((final_group['no_of_bids'] >= 2) & (final_group['no_of_bids'] <= 5)).sum(),
                                ((final_group['no_of_bids'] >= 6) & (final_group['no_of_bids'] <= 10)).sum(),
                                (final_group['no_of_bids'] > 10).sum(),
                            ]
                        (
                            breakdown['total'][ct][ak][rk][pdv].append(vals[0]),
                            breakdown['confirmed'][ct][ak][rk][pdv].append(vals[1]),
                            breakdown['non_confirmed'][ct][ak][rk][pdv].append(vals[2]),
                            breakdown['completed'][ct][ak][rk][pdv].append(vals[3]),
                            breakdown['cancelled_from_confirmed'][ct][ak][rk][pdv].append(vals[4]),
                            breakdown['zero_bid'][ct][ak][rk][pdv].append(vals[5]),
                            breakdown['bid_2_5'][ct][ak][rk][pdv].append(vals[6]),
                            breakdown['bid_6_10'][ct][ak][rk][pdv].append(vals[7]),
                            breakdown['bid_10_plus'][ct][ak][rk][pdv].append(vals[8])
                        )

    daily_rows = []
    for i, day in enumerate(grouped.groups.keys()):
        group = grouped.get_group(day)
        weekday = group['weekday'].iloc[0]
        date_label = f"{weekday}, {day.strftime('%d %b %Y')}"
        total = totalTrips[i]
        confirmed = confirmedTrips[i]
        non_confirmed = nonConfirmedTrips[i]
        completed = completedTrips[i]
        cancelled_from_confirmed = cancelledTrips[i]
        zero_bid = zeroBidTrips[i]
        trip_still_confirmed = (group['trip_status'] == 'Trip Confirmed').sum()
        cancelled_by_customer = ((group['fare'].notna()) & (group['trip_status'] == 'Cancelled') & (group['cancelled_by'] == 'Customer')).sum()
        cancelled_by_driver = ((group['fare'].notna()) & (group['trip_status'] == 'Cancelled') & (group['cancelled_by'] == 'Driver')).sum()

        daily_rows.append({
            'date': date_label,
            'total_num': total,
            'confirmed_num': confirmed,
            'completed_num': completed,
            'cancelled_num': cancelled_from_confirmed,
            'total': total,
            'confirmed': f"{confirmed} (100%)",
            'non_confirmed': f"{non_confirmed} ({pct(non_confirmed, total)})",
            'trip_still_confirmed': f"{trip_still_confirmed} ({pct(trip_still_confirmed, confirmed)})",
            'completed': f"{completed} ({pct(completed, confirmed)})",
            'cancelled_from_confirmed': f"{cancelled_from_confirmed} ({pct(cancelled_from_confirmed, confirmed)})",
            'cancelled_by_customer': f"{cancelled_by_customer} ({pct(cancelled_by_customer, cancelled_from_confirmed)})",
            'cancelled_by_driver': f"{cancelled_by_driver} ({pct(cancelled_by_driver, cancelled_from_confirmed)})",
            'zero_bid': f"{zero_bid} ({pct(zero_bid, total)})",
        })

    totals_row = {
        'date': 'TOTAL',
        'total_num': totals_acc['total'],
        'confirmed_num': totals_acc['confirmed'],
        'completed_num': totals_acc['completed'],
        'cancelled_num': totals_acc['cancelled'],
        'total': totals_acc['total'],
        'confirmed': f"{totals_acc['confirmed']} (100%)",
        'non_confirmed': f"{totals_acc['non_confirmed']} ({pct(totals_acc['non_confirmed'], totals_acc['total'])})",
        'trip_still_confirmed': f"0 (0%)",
        'completed': f"{totals_acc['completed']} ({pct(totals_acc['completed'], totals_acc['confirmed'])})",
        'cancelled_from_confirmed': f"{totals_acc['cancelled']} ({pct(totals_acc['cancelled'], totals_acc['confirmed'])})",
        'cancelled_by_customer': f"0 (0%)",
        'cancelled_by_driver': f"0 (0%)",
        'zero_bid': f"{totals_acc['zero_bid']} ({pct(totals_acc['zero_bid'], totals_acc['total'])})"
    }
    daily_rows.append(totals_row)

    chart_payload = {
        'labels': [str(x) for x in dates],
        'series': {
            'total': totalTrips,
            'confirmed': confirmedTrips,
            'non_confirmed': nonConfirmedTrips,
            'completed': completedTrips,
            'cancelled_from_confirmed': cancelledTrips,
            'zero_bid': zeroBidTrips,
            'bid_2_5': bid2_5Trips,
            'bid_6_10': bid6_10Trips,
            'bid_10_plus': bid10PlusTrips,
            'new_customer': newCustomerTrips,
            'old_customer': oldCustomerTrips,
            'repeat_customer': repeatTrips,
            'non_repeat_customer': nonRepeatTrips,
        },
        'car_types': car_types_with_all,
        'pickup_divs': pickup_divs_with_all,
        'breakdown': breakdown
    }

    # --- NEW PROMO CODE SUMMARY SECTION ---

    # --- PROMO CODE SUMMARY SECTION ---
    # --- PROMO CODE SUMMARY SECTION ---

    # Normalize promo codes: lowercase and strip whitespace
    trip_df['promo_code_norm'] = trip_df['promo_code'].astype(str).str.strip().str.lower()

    # Group by normalized promo codes
    promo_grouped = trip_df.groupby('promo_code_norm', sort=False)  # keep original order

    # Prepare table rows
    promo_rows = []
    for promo, group in promo_grouped:
        trip_request = len(group)
        confirmed = group['fare'].notna().sum()
        completed = ((group['fare'].notna()) & (~group['trip_status'].isin(['Trip Confirmed', 'Cancelled']))).sum()
        
        confirmed_pct = f"{(confirmed / trip_request * 100):.0f}%" if trip_request else "0%"
        completed_pct = f"{(completed / confirmed * 100):.0f}%" if confirmed else "0%"

        promo_rows.append({
            'promo_code': promo or 'N/A',
            'trip_request': trip_request,
            'confirmed': confirmed,
            'confirmed_pct': confirmed_pct,
            'completed': completed,
            'completed_pct': completed_pct
        })

    # Sort promo rows by Trip Request descending
    promo_rows.sort(key=lambda x: x['trip_request'], reverse=True)

    # Total row for all promo codes
    total_trip_request = trip_df.shape[0]
    total_confirmed = trip_df['fare'].notna().sum()
    total_completed = ((trip_df['fare'].notna()) & (~trip_df['trip_status'].isin(['Trip Confirmed', 'Cancelled']))).sum()

    promo_total_row = {
        'promo_code': 'TOTAL',
        'trip_request': total_trip_request,
        'confirmed': total_confirmed,
        'confirmed_pct': f"{(total_confirmed / total_trip_request * 100):.0f}%" if total_trip_request else "0%",
        'completed': total_completed,
        'completed_pct': f"{(total_completed / total_confirmed * 100):.0f}%" if total_confirmed else "0%"
    }
    promo_rows.append(promo_total_row)

    # Chart payload for frontend plotting
    promo_chart_payload = {
        'labels': [row['promo_code'] for row in promo_rows],
        'series': {
            'trip_request': [row['trip_request'] for row in promo_rows],
            'confirmed': [row['confirmed'] for row in promo_rows],
            'completed': [row['completed'] for row in promo_rows],
        }
    }
    promo_chart_json = json.dumps(promo_chart_payload, default=int)

    # --- END PROMO CODE SUMMARY SECTION ---

    # --- END PROMO CODE SUMMARY SECTION ---


    # --- BID NUMBER / CANCELLATION TIME SUMMARY (FINAL FIXED VERSION) ---


    # --- BID CATEGORY ---
    trip_df['no_of_bids_clean'] = pd.to_numeric(trip_df['no_of_bids'], errors='coerce')

    def classify_bid(n):
        if pd.isna(n):
            return 'No Bid Trip'
        if n == 1:
            return '1 Bid'
        if 2 <= n <= 5:
            return '2-5 Bid'
        if 6 <= n <= 10:
            return '6-10 Bid'
        if n >= 11:
            return '10+ Bid'
        return 'No Bid Trip'

    trip_df['bid_range_label'] = trip_df['no_of_bids_clean'].apply(classify_bid)

    # --- CANCELLED TRIPS ---
    cancelled = trip_df[trip_df['trip_status'] == 'Cancelled'].copy()
    cancelled['created_at'] = pd.to_datetime(cancelled['created_at'], errors='coerce')
    cancelled['cancelled_at'] = pd.to_datetime(cancelled.get('cancelled_at', pd.NaT), errors='coerce')

    # Cancellation time in minutes
    cancelled['cancelled_time_min'] = (
        (cancelled['cancelled_at'] - cancelled['created_at']).dt.total_seconds() / 60
    )
    cancelled.loc[cancelled['cancelled_time_min'] < 0, 'cancelled_time_min'] = np.nan

    # Round to nearest minute and cap at 60
    cancelled['cancel_minute'] = cancelled['cancelled_time_min'].round().fillna(0).astype(int)
    cancelled.loc[cancelled['cancel_minute'] > 60, 'cancel_minute'] = 60

    # --- HEATMAP DATA ---
    bid_categories = ['No Bid Trip', '1 Bid', '2-5 Bid', '6-10 Bid', '10+ Bid']
    heatmap_data = []

    for bid in bid_categories:
        row_cancel = cancelled[cancelled['bid_range_label'] == bid]
        counts = [row_cancel[row_cancel['cancel_minute'] == m].shape[0] for m in range(1, 61)]
        heatmap_data.append({
            'bid': bid,
            'trip_request': trip_df[trip_df['bid_range_label'] == bid].shape[0],
            'counts': counts
        })

    minute_columns = list(range(1, 61))  # 1..60 minutes




    chart_json = json.dumps(chart_payload, default=int)

    # --- RENDER PAGE ---
    return render(request, 'tripdata/daily_report.html', {
        'daily_rows': daily_rows,                  # Day-wise trip summary
        'chart_json': chart_json,                  # Chart.js payload for trips
        'chart_car_types': car_types,              # Car types for filters
        'pickup_divs': pickup_divs,                # Pickup divisions for filters
        'heatmap_data': heatmap_data,              # Bid vs cancellation minute heatmap
        'minute_columns': minute_columns,          # Columns 1..60 for template
        'promo_rows': promo_rows,                  # Template-safe promo code summary
        'promo_chart_json': promo_chart_json       # Chart.js payload for promo codes
    })






import os
import json
import pandas as pd
from django.conf import settings
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from shapely.geometry import shape, Point
from rtree import index
from tqdm import tqdm
from .models import TripDataUpload


@login_required
def non_confirmed_live5min_flagged_view(request, name):
    """
    Creates upazila flag rankings and exports full data to be used in HTML.
    """

    # --- Load uploaded files ---
    trip_file = TripDataUpload.objects.filter(file_type='trip', name=name).first()
    testdata_file = TripDataUpload.objects.filter(file_type='testdata').order_by('-uploaded_at').first()

    if not trip_file or not testdata_file:
        return render(request, 'tripdata/daily_report.html', {
            'error': 'Please upload both Trip and TestData files first.'
        })

    # --- Columns we need ---
    trip_cols = [
        'booking_id', 'customer_phone_no', 'fare', 'trip_status',
        'created_at', 'cancelled_at', 'no_of_bids',
        'pickup_lat', 'pickup_long'
    ]
    testdata_cols = ['Testing Number']

    # --- Read trip & test data ---
    trip_df = pd.read_excel(trip_file.file.path, usecols=lambda x: x in trip_cols, engine='openpyxl')
    testdata_df = pd.read_excel(testdata_file.file.path, usecols=lambda x: x in testdata_cols, engine='openpyxl')

    # --- Clean phone numbers & remove test ones ---
    trip_df['clean_phone'] = (
        trip_df['customer_phone_no'].astype(str)
        .str.replace(r'\s+', '', regex=True)
        .str.lstrip('0')
    )
    test_numbers = set(
        testdata_df['Testing Number'].astype(str)
        .str.replace(r'\s+', '', regex=True)
        .str.lstrip('0')
        .values
    )
    trip_df = trip_df[~trip_df['clean_phone'].isin(test_numbers)]

    # --- Parse datetime & compute live minutes ---
    trip_df['created_at'] = pd.to_datetime(trip_df['created_at'], errors='coerce')
    trip_df['cancelled_at'] = pd.to_datetime(trip_df['cancelled_at'], errors='coerce')
    trip_df = trip_df.dropna(subset=['created_at', 'cancelled_at']).copy()
    trip_df['live_minutes'] = (trip_df['cancelled_at'] - trip_df['created_at']).dt.total_seconds() / 60.0

    # --- Filter: non-confirmed & live > 5 mins ---
    filtered_df = trip_df[trip_df['fare'].isna() & (trip_df['live_minutes'] > 5)].copy()

    # --- Flag low-bid trips ---
    filtered_df['no_of_bids'] = pd.to_numeric(filtered_df['no_of_bids'], errors='coerce').fillna(0).astype(int)
    filtered_df['flag'] = (filtered_df['no_of_bids'] < 4).astype(int)

    # --- Load GeoJSON (loc.json) ---
    loc_file_path = os.path.join(settings.BASE_DIR, 'loc.json')
    if not os.path.exists(loc_file_path):
        return render(request, 'tripdata/daily_report.html', {
            'error': 'loc.json not found. Please add it in BASE_DIR.'
        })

    with open(loc_file_path, 'r', encoding='utf-8') as f:
        geojson = json.load(f)

    # --- Build spatial index ---
    features = []
    idx = index.Index()
    for pos, feature in enumerate(geojson.get('features', [])):
        geom = shape(feature['geometry'])
        features.append((geom, feature.get('properties', {})))
        idx.insert(pos, geom.bounds)

    def find_admin_info(lon, lat):
        if pd.isna(lon) or pd.isna(lat):
            return {"division": "", "district": "", "upazila": "", "union": ""}
        point = Point(float(lon), float(lat))
        for pos in idx.intersection((point.x, point.y, point.x, point.y)):
            geom, props = features[pos]
            if geom.contains(point):
                return {
                    "division": props.get("NAME_1", ""),
                    "district": props.get("NAME_2", ""),
                    "upazila": props.get("NAME_3", ""),
                    "union": props.get("NAME_4", "")
                }
        return {"division": "", "district": "", "upazila": "", "union": ""}

    # --- Map pickup coordinates to location ---
    mapped_rows = []
    for _, row in tqdm(filtered_df.iterrows(), total=len(filtered_df), desc="Mapping upazila"):
        lat, lon = row.get('pickup_lat'), row.get('pickup_long')
        loc = find_admin_info(lon, lat)
        row_dict = row.to_dict()
        row_dict['division_name'] = loc['division']
        row_dict['district_name'] = loc['district']  # <-- added
        row_dict['upazila_name'] = loc['upazila']
        row_dict['union_name'] = loc['union']
        mapped_rows.append(row_dict)

    if not mapped_rows:
        return render(request, 'tripdata/daily_report.html', {
            'error': 'No matching non-confirmed live trips found.'
        })

    mapped_df = pd.DataFrame(mapped_rows)

    # --- Sum flags by upazila ---
    sum_df = mapped_df.groupby('upazila_name', as_index=False)['flag'].sum().rename(columns={'flag': 'flag_sum'})
    sum_df = sum_df.sort_values(by='flag_sum', ascending=False).reset_index(drop=True)
    sum_df['order'] = range(1, len(sum_df) + 1)

    # --- Count both 0 and 1 flags per upazila ---
    flag1_df = mapped_df.groupby('upazila_name')['flag'].sum().reset_index().rename(columns={'flag': 'flag_1_count'})
    flag0_df = mapped_df.groupby('upazila_name')['flag'].apply(lambda x: (x == 0).sum()).reset_index().rename(columns={'flag': 'flag_0_count'})

    # --- Merge counts and order ---
    sum_df = sum_df.merge(flag1_df, on='upazila_name', how='left')
    sum_df = sum_df.merge(flag0_df, on='upazila_name', how='left')

    # --- Merge order back to main dataframe ---
    final_df = mapped_df.merge(
        sum_df[['upazila_name', 'order', 'flag_sum', 'flag_1_count', 'flag_0_count']],
        on='upazila_name', how='left'
    )


    # --- Prepare JS array for HTML use (with district_name) ---
    js_array = final_df.to_dict(orient='records')
    js_var_name = f"{name}_upazilaData"

    # Convert all Timestamps and NaT to strings before dumping
    def serialize_for_json(obj):
        if isinstance(obj, (pd.Timestamp,)):
            return obj.isoformat()
        elif pd.isna(obj):
            return None
        return obj

    js_code = json.dumps(js_array, ensure_ascii=False, default=serialize_for_json)

    # --- Prepare summary ---
    top_upazilas = sum_df.head(10).to_dict(orient='records')

    # --- Render into HTML template ---
    return render(request, 'tripdata/non_confirmed_flagged.html', {
        'dataset_name': name,
        'top_upazilas': top_upazilas,
        'js_code': js_code,  # pass the JS variable as text
        'total_rows': len(final_df),
        'unique_upazilas': len(sum_df)
    })



import os
import json
import pandas as pd
from shapely.geometry import shape, Point
from rtree import index
from tqdm import tqdm
from django.conf import settings
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from .models import TripDataUpload


@login_required
def algorithm_view(request, name, division, district, upazila):
    # === Load required files ===
    required_types = ['Location', 'Bid', 'Trip', 'Driver']
    files = {}
    for ftype in required_types:
        file_obj = (
            TripDataUpload.objects
            .filter(file_type__iexact=ftype, name__icontains=name)
            .order_by('-uploaded_at')
            .first()
        )
        if file_obj:
            files[ftype] = file_obj

    missing = [ft for ft in required_types if ft not in files]
    if missing:
        return render(request, 'tripdata/algorithm.html', {
            'error': f"Missing files for: {', '.join(missing)}. Please upload all required files first."
        })

    # === Helper: clean Excel ===
    def clean_excel(path):
        df = pd.read_excel(path, engine='openpyxl')
        df.columns = df.columns.str.strip().str.replace(r'\s+', '_', regex=True).str.lower()
        df = df.applymap(lambda x: str(x).strip() if isinstance(x, str) else x)
        return df.dropna(how='all')

    loc_df = clean_excel(files['Location'].file.path)
    loc_df = loc_df.applymap(lambda x: ''.join(str(x).split()) if pd.notnull(x) else x)

    bid_df = clean_excel(files['Bid'].file.path)
    bid_df = bid_df.applymap(lambda x: ''.join(str(x).split()) if pd.notnull(x) else x)

    trip_df = clean_excel(files['Trip'].file.path)
    trip_df = trip_df.applymap(lambda x: ''.join(str(x).split()) if pd.notnull(x) else x)

    driver_df = clean_excel(files['Driver'].file.path)
    driver_df = driver_df.applymap(lambda x: ''.join(str(x).split()) if pd.notnull(x) else x)

    # === Ensure pickup coords exist ===
    for col in ['pickup_lat', 'pickup_long']:
        if col not in trip_df.columns:
            trip_df[col] = None

    # === Merge Trip + Bid ===
    possible_car_cols = [c for c in trip_df.columns if 'car_type' in c]
    trip_cols_found = ['booking_id', 'pickup_lat', 'pickup_long']
    if possible_car_cols:
        trip_cols_found.append(possible_car_cols[0])  # car_type_x

    trip_bid_df = pd.merge(
        bid_df,
        trip_df[trip_cols_found],
        on='booking_id',
        how='left'
    )

    # Preserve your original car_type logic exactly
    trip_bid_df['car_type'] = trip_bid_df['car_type_y'] if 'car_type_y' in trip_bid_df.columns else None
    if possible_car_cols:
        trip_bid_df['car_type'] = trip_bid_df[possible_car_cols[0]]
    car_col = possible_car_cols[0] if possible_car_cols else None

    # === Merge Driver + Location ===
    merged_driver_loc = pd.merge(
        driver_df,
        loc_df,
        left_on='present_thana',
        right_on='upazila',
        how='left'
    )
    merged_driver_loc.rename(columns={'lat': 'driver_lat', 'long': 'driver_long'}, inplace=True)

    # === Merge Trip+Bid with Driver+Location ===
    driver_phone_col = next((c for c in bid_df.columns if 'driver' in c and 'phone' in c), None)
    if not driver_phone_col:
        return render(request, 'tripdata/algorithm.html', {
            'error': "Couldn't find 'driver_phone_no' column in Bid file."
        })

    merged_final = pd.merge(
        trip_bid_df,
        merged_driver_loc,
        left_on=driver_phone_col,
        right_on='mobile',
        how='left'
    )

    # === Keep relevant columns ===
    cols_to_keep = ['booking_id', 'mobile', 'driver_lat', 'driver_long', 'pickup_lat', 'pickup_long']
    if car_col:
        cols_to_keep.append('car_type')
    filtered_df = merged_final[cols_to_keep].copy()

    # === Load loc.json and build spatial index ===
    loc_file_path = os.path.join(settings.BASE_DIR, 'loc.json')
    if not os.path.exists(loc_file_path):
        return render(request, 'tripdata/algorithm.html', {
            'error': 'loc.json not found. Please add it in BASE_DIR.'
        })

    with open(loc_file_path, 'r', encoding='utf-8') as f:
        geojson = json.load(f)

    features = []
    idx = index.Index()
    for pos, feature in enumerate(geojson.get('features', [])):
        geom = shape(feature['geometry'])
        features.append((geom, feature.get('properties', {})))
        idx.insert(pos, geom.bounds)

    def find_admin_info(lon, lat):
        if pd.isna(lon) or pd.isna(lat):
            return {"division": "", "district": "", "upazila": ""}
        try:
            point = Point(float(lon), float(lat))
        except (ValueError, TypeError):
            return {"division": "", "district": "", "upazila": ""}
        for pos in idx.intersection((point.x, point.y, point.x, point.y)):
            geom, props = features[pos]
            if geom.contains(point):
                return {
                    "division": props.get("NAME_1", ""),
                    "district": props.get("NAME_2", ""),
                    "upazila": props.get("NAME_3", "")
                }
        return {"division": "", "district": "", "upazila": ""}

    # === Map driver and pickup coordinates ===
    mapped_rows = []
    for _, row in tqdm(filtered_df.iterrows(), total=len(filtered_df), desc="Mapping coordinates"):
        driver_loc = find_admin_info(row.get('driver_long'), row.get('driver_lat'))
        pickup_loc = find_admin_info(row.get('pickup_long'), row.get('pickup_lat'))
        row_dict = row.to_dict()
        row_dict['driver_division'] = driver_loc['division']
        row_dict['driver_district'] = driver_loc['district']
        row_dict['driver_upazila'] = driver_loc['upazila']
        row_dict['pickup_division'] = pickup_loc['division']
        row_dict['pickup_district'] = pickup_loc['district']
        row_dict['pickup_upazila'] = pickup_loc['upazila']
        mapped_rows.append(row_dict)

    mapped_df = pd.DataFrame(mapped_rows)
    if mapped_df.empty:
        return render(request, 'tripdata/algorithm.html', {'error': 'No valid mapped coordinates found.'})

    # === Normalize division, district, and upazila names ===
    utm_division_norm = division.strip().replace(" ", "").lower()
    utm_district_norm = district.strip().replace(" ", "").lower()
    utm_upazila_norm = upazila.strip().replace(" ", "").lower()
    
    mapped_df['driver_division_norm'] = mapped_df['driver_division'].astype(str).str.strip().str.replace(" ", "").str.lower()
    mapped_df['driver_district_norm'] = mapped_df['driver_district'].astype(str).str.strip().str.replace(" ", "").str.lower()
    mapped_df['driver_upazila_norm'] = mapped_df['driver_upazila'].astype(str).str.strip().str.replace(" ", "").str.lower()
    
    mapped_df['pickup_division_norm'] = mapped_df['pickup_division'].astype(str).str.strip().str.replace(" ", "").str.lower()
    mapped_df['pickup_district_norm'] = mapped_df['pickup_district'].astype(str).str.strip().str.replace(" ", "").str.lower()
    mapped_df['pickup_upazila_norm'] = mapped_df['pickup_upazila'].astype(str).str.strip().str.replace(" ", "").str.lower()

    # === Validate drivers against Bid file before counting ===
    valid_drivers = set(bid_df[driver_phone_col].dropna().astype(str).unique())
    mapped_df = mapped_df[mapped_df['mobile'].astype(str).isin(valid_drivers)]

    # === Global Driver-centric Table ===
    driver_df_filtered = mapped_df[
        (mapped_df['driver_division_norm'] == utm_division_norm) &
        (mapped_df['driver_district_norm'] == utm_district_norm) &
        (mapped_df['driver_upazila_norm'] == utm_upazila_norm)
    ]
    driver_total_unique = driver_df_filtered['mobile'].nunique()
    driver_group = (
        driver_df_filtered.groupby(['pickup_district', 'pickup_upazila'])
        .agg(
            bid_count=('booking_id', 'count'),
            unique_drivers=('mobile', 'nunique')
        )
        .reset_index()
    )
    driver_group['total_unique_drivers'] = int(driver_total_unique)
    driver_group = driver_group.sort_values(by=['unique_drivers', 'bid_count'], ascending=[False, False])
    driver_group['order'] = range(1, len(driver_group) + 1)

    # === Global Pickup-centric Table ===
    pickup_df_filtered = mapped_df[
        (mapped_df['pickup_division_norm'] == utm_division_norm) &
        (mapped_df['pickup_district_norm'] == utm_district_norm) &
        (mapped_df['pickup_upazila_norm'] == utm_upazila_norm)
    ]
    zone_wise_unique_drivers = mapped_df.groupby('driver_upazila')['mobile'].nunique().to_dict()

    pickup_group = (
        pickup_df_filtered.groupby(['pickup_district', 'pickup_upazila', 'driver_district', 'driver_upazila'])
        .agg(
            bid_count=('booking_id', 'count'),
            unique_drivers=('mobile', 'nunique')  # new column for unique drivers
        )
        .reset_index()
    )

    pickup_group['zone_wise_unique_drivers'] = pickup_group['driver_upazila'].map(zone_wise_unique_drivers)
    pickup_total_unique = pickup_df_filtered['mobile'].nunique()
    pickup_group['total_unique_drivers'] = int(pickup_total_unique)

    pickup_group = pickup_group.sort_values(
        by=['zone_wise_unique_drivers', 'bid_count'],
        ascending=[False, False]
    )
    pickup_group['order'] = range(1, len(pickup_group) + 1)

    print("Columns in mapped_df:")
    print(mapped_df.columns.tolist())

    # === Filter Pallabi drivers ===
    # 1️⃣ Filter mapped_df for Pallabi drivers
    pallabi_df = mapped_df[mapped_df['driver_upazila_norm'] == 'pallabi']

    # 2️⃣ Count unique drivers per car_type in Pallabi
    pallabi_zone_wise = (
        pallabi_df.groupby(['driver_upazila', 'car_type'])['mobile']
        .nunique()
        .reset_index()
    )
    # Add combined key
    pallabi_zone_wise['driver_upazila_car_type'] = (
        pallabi_zone_wise['driver_upazila'] + "_" + pallabi_zone_wise['car_type'].astype(str)
    )

    # 3️⃣ Get the set of driver phones in Bid
    driver_phone_col = next((c for c in bid_df.columns if 'driver' in c.lower() and 'phone' in c.lower()), None)
    if driver_phone_col is None:
        raise ValueError("Driver phone column not found in bid_df")

    bid_driver_set = set(bid_df[driver_phone_col].dropna().astype(str))

    # 4️⃣ Check which Pallabi drivers are NOT in bid_df
    pallabi_df['in_bid'] = pallabi_df['mobile'].astype(str).isin(bid_driver_set)

    # 5️⃣ Count unique drivers per car_type, including how many are missing in bid
    missing_drivers_summary = (
        pallabi_df.groupby(['driver_upazila', 'car_type'])
        .agg(
            total_unique_drivers=('mobile', 'nunique'),
            missing_in_bid=('in_bid', lambda x: (~x).sum())
        )
        .reset_index()
    )
    # Add combined key
    missing_drivers_summary['driver_upazila_car_type'] = (
        missing_drivers_summary['driver_upazila'] + "_" + missing_drivers_summary['car_type'].astype(str)
    )

    # 6️⃣ Print
    print("Pallabi drivers per car type and missing in Bid:")
    print(missing_drivers_summary[['driver_upazila', 'car_type', 'total_unique_drivers', 'missing_in_bid', 'driver_upazila_car_type']])

    # === Car Type Tables ===
    car_type_values = mapped_df['car_type'].dropna().unique()
    car_type_tables = []

    for ctype in car_type_values:
        df_ct = mapped_df[mapped_df['car_type'] == ctype]

        driver_df_ct = df_ct[
            (df_ct['driver_division_norm'] == utm_division_norm) &
            (df_ct['driver_district_norm'] == utm_district_norm) &
            (df_ct['driver_upazila_norm'] == utm_upazila_norm)
        ]
        driver_total_unique_ct = driver_df_ct['mobile'].nunique()
        driver_group_ct = (
            driver_df_ct.groupby(['pickup_district', 'pickup_upazila'])
            .agg(
                bid_count=('booking_id', 'count'),
                unique_drivers=('mobile', 'nunique')
            )
            .reset_index()
        )
        driver_group_ct['total_unique_drivers'] = int(driver_total_unique_ct)
        driver_group_ct = driver_group_ct.sort_values(by=['unique_drivers', 'bid_count'], ascending=[False, False])
        driver_group_ct['order'] = range(1, len(driver_group_ct) + 1)

        pickup_df_ct = df_ct[
            (df_ct['pickup_division_norm'] == utm_division_norm) &
            (df_ct['pickup_district_norm'] == utm_district_norm) &
            (df_ct['pickup_upazila_norm'] == utm_upazila_norm)
        ]
        zone_wise_unique_drivers_ct = df_ct.groupby('driver_upazila')['mobile'].nunique().to_dict()

        pickup_group_ct = (
            pickup_df_ct.groupby(['pickup_district', 'pickup_upazila', 'driver_district', 'driver_upazila'])
            .agg(
                bid_count=('booking_id', 'count'),
                unique_drivers=('mobile', 'nunique')  # new column for unique drivers
            )
            .reset_index()
        )

        pickup_group_ct['zone_wise_unique_drivers'] = pickup_group_ct['driver_upazila'].map(zone_wise_unique_drivers_ct)
        pickup_total_unique_ct = pickup_df_ct['mobile'].nunique()
        pickup_group_ct['total_unique_drivers'] = int(pickup_total_unique_ct)

        pickup_group_ct = pickup_group_ct.sort_values(
            by=['zone_wise_unique_drivers', 'bid_count'],
            ascending=[False, False]
        )
        pickup_group_ct['order'] = range(1, len(pickup_group_ct) + 1)


        car_type_tables.append({
            'car_type': ctype,
            'driver_data': driver_group_ct.to_dict('records'),
            'pickup_data': pickup_group_ct.to_dict('records')
        })

    # === Convert to JSON ===
    driver_table_json = driver_group.to_json(orient='records', force_ascii=False)
    pickup_table_json = pickup_group.to_json(orient='records', force_ascii=False)

    # === Render ===
    return render(request, 'tripdata/algorithm.html', {
        'driver_table_json': driver_table_json,
        'pickup_table_json': pickup_table_json,
        'car_type_tables': car_type_tables,
        'upazila': upazila,
        'name': name,
    })




from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from .models import TripDataUpload
import os
import pandas as pd
from shapely.geometry import shape, Point
from rtree import index
import json
import re

@login_required
def algorithm_report_view(request, name, division, district, upazila):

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
        'green': {'sedan': 350, 'sedan premium':350, 'noah':400, 'hiace':400},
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
                  'driver_division','driver_district','driver_upazila','driver_union','route_type','bid_minute','customer_no_of_trips']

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
    print(f"Parameters: name={name}")

    # === Load required files ===
    required_types = ['Bid', 'Trip']
    files = {}
    for ftype in required_types:
        file_obj = TripDataUpload.objects.filter(file_type__iexact=ftype, name__icontains=name).order_by('-uploaded_at').first()
        if file_obj:
            files[ftype] = file_obj
            print(f"Loaded {ftype} file: {file_obj.file.name}")

    missing = [ft for ft in required_types if ft not in files]
    if missing:
        return render(request, 'tripdata/report.html', {'error': f"Missing files for: {', '.join(missing)}. Please upload all required files first.", 'name': name})

    # === Load single SFQ file ===
    sfq_file = TripDataUpload.objects.filter(file_type__iexact='SFQ').order_by('-uploaded_at').first()
    if not sfq_file:
        return render(request, 'tripdata/report.html', {'error': "SFQ file not found. Please upload one SFQ file.", 'name': name})
    print(f"Loaded SFQ file: {sfq_file.file.name}")

    # === Helper: clean Excel ===
    def clean_excel(path):
        df = pd.read_excel(path, engine='openpyxl')
        df.columns = df.columns.str.strip().str.replace(r'\s+', '_', regex=True).str.lower()
        df = df.applymap(lambda x: str(x).strip() if isinstance(x, str) else x)
        return df.dropna(how='all')

    # === Load and clean all files ===
    bid_df = clean_excel(files['Bid'].file.path)
    trip_df = clean_excel(files['Trip'].file.path)
    sfq_df = clean_excel(sfq_file.file.path)
    
    print(f"Initial row counts - Bid: {len(bid_df)}, Trip: {len(trip_df)}, SFQ: {len(sfq_df)}")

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

    # === Merge Trip + Bid ===
    trip_bid_df = pd.merge(trip_df, bid_df, on='booking_id', how='left')
    trip_bid_df['car_type'] = trip_bid_df.get('car_type_x', trip_bid_df.get('car_type', None))
    print(f"Trip+Bid merge: {len(trip_bid_df)} rows")

    # === Find and rename driver phone columns ===
    possible_bid_cols = [c for c in trip_bid_df.columns if 'driver_phone_no' in c.lower() and c.endswith('_y')]
    possible_confirmed_cols = [c for c in trip_bid_df.columns if 'driver_phone_no' in c.lower() and c.endswith('_x')]
    
    if not possible_bid_cols:
        return render(request, 'tripdata/report.html', {'error': f"Bid driver_phone_no column not found. Columns: {trip_bid_df.columns.tolist()}", 'name': name})
    
    bid_phone_col = possible_bid_cols[0]
    confirmed_phone_col = possible_confirmed_cols[0] if possible_confirmed_cols else None
    
    print(f"\nSample {bid_phone_col} before cleaning: {trip_bid_df[bid_phone_col].head(3).tolist()}")
    trip_bid_df['bid_driver_phone_no'] = trip_bid_df[bid_phone_col].apply(clean_phone_number)
    trip_bid_df['confirmed_driver_phone_no'] = trip_bid_df[confirmed_phone_col].apply(clean_phone_number) if confirmed_phone_col else ''
    print(f"Sample bid_driver_phone_no after cleaning: {trip_bid_df['bid_driver_phone_no'].head(3).tolist()}")
    print(f"Bid phones with valid data: {trip_bid_df['bid_driver_phone_no'].ne('').sum()} / {len(trip_bid_df)}")

    # === Use trip_bid_df as combined_df (no driver/location merge) ===
    combined_df = trip_bid_df.copy()
    print(f"Combined df: {len(combined_df)} rows")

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

    # === NO LOCATION FILTERING - REMOVED ===
    print(f"\n=== NO LOCATION FILTERING APPLIED ===")
    print(f"Total rows in dataset: {len(combined_df)}")

    if len(combined_df) == 0:
        print("WARNING: No data after processing!")
        return render(request, 'tripdata/report.html', {'error': f"No trips found after processing", 'report_json': '[]', 'name': name})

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

    # === Driver admin levels (set to empty since no driver location data) ===
    print("Setting driver admin levels to empty (no driver location data)...")
    combined_df['driver_division'] = ''
    combined_df['driver_district'] = ''
    combined_df['driver_upazila'] = ''
    combined_df['driver_union'] = ''
    combined_df['driver_lat'] = None
    combined_df['driver_long'] = None

    # === Bid time calculations ===
    combined_df['bid_time'] = pd.to_datetime(combined_df['bid_time'], errors='coerce')
    combined_df['created_at'] = pd.to_datetime(combined_df['created_at'], errors='coerce')
    combined_df['bid_minute'] = (combined_df['bid_time'] - combined_df['created_at']).dt.total_seconds() / 60
    combined_df['bid_minute'] = combined_df['bid_minute'].apply(lambda x: int(round(x)) if pd.notnull(x) else 0)
    combined_df['5_minutes_bid'] = combined_df['bid_minute'].apply(lambda x: 1 if pd.notnull(x) and x < 6 else 0)

    # === Adjusted fare algorithm ===
    fixed_costs = {
        'green': {'sedan': 350, 'sedan premium':350, 'noah':400, 'hiace':450},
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
                  'driver_division','driver_district','driver_upazila','driver_union','route_type','bid_minute','customer_no_of_trips']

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

    print("=====================================================================\n")

    return render(request, 'tripdata/report.html', {'report_json': report_json, 'name': name})





#kpi report starts from here


from django.shortcuts import render
from datetime import datetime
import calendar
import pandas as pd
from .models import KpiDataUpload, TripDataUpload

def kpireporthome(request, date):
    """
    KPI slideshow for a given date.
    URL format: 'Oct. 16, 2025'
    """
    # --- Parse date ---
    try:
        uploaded_at_date = datetime.strptime(date, "%b. %d, %Y").date()
    except ValueError:
        return render(request, "tripdata/daily_report.html", {
            "error": "Invalid date format. Use 'Oct. 16, 2025'."
        })

    # --- Load trip file for the date ---
    trip_file = KpiDataUpload.objects.filter(
        file_type='trip',
        uploaded_at__date=uploaded_at_date
    ).first()

    # --- Load latest testdata file ---
    testdata_file = TripDataUpload.objects.filter(file_type='testdata').order_by('-uploaded_at').first()

    if not trip_file or not testdata_file:
        return render(request, "tripdata/daily_report.html", {
            "error": "Please upload both Trip and TestData files first."
        })

    # --- Columns to read ---
    trip_cols = ['booking_id', 'customer_phone_no', 'fare', 'trip_status']
    testdata_cols = ['Testing Number']

    # --- Read Excel files ---
    trip_df = pd.read_excel(trip_file.file.path, usecols=lambda x: x in trip_cols, engine='openpyxl')
    test_df = pd.read_excel(testdata_file.file.path, usecols=lambda x: x in testdata_cols, engine='openpyxl')

    # --- Normalize phone numbers ---
    trip_df['clean_phone'] = (
        trip_df['customer_phone_no'].astype(str)
        .str.replace(r'\s+', '', regex=True)
        .str.lstrip('0')
    )

    test_numbers = set(
        test_df['Testing Number'].astype(str)
        .str.replace(r'\s+', '', regex=True)
        .str.lstrip('0')
        .values
    )

    # --- Count test trips ---
    test_trip_count = trip_df[trip_df['clean_phone'].isin(test_numbers)].shape[0]
    print(f"Number of test trips: {test_trip_count}")

    # --- Exclude test numbers ---
    trip_df = trip_df[~trip_df['clean_phone'].isin(test_numbers)]

    # --- Normalize trip_status ---
    trip_df['trip_status'] = trip_df['trip_status'].astype(str).str.strip()

    # --- Trip Confirmed KPI ---
    trip_df['fare'] = pd.to_numeric(trip_df['fare'], errors='coerce')
    trip_confirmed = trip_df[
        (trip_df['fare'].notna()) & (trip_df['fare'] != 0)
    ]['booking_id'].nunique()
    print(f"Trip Confirmed count: {trip_confirmed}")

    # --- Trip Completed KPI ---
    trip_completed = trip_df[
        ~trip_df['trip_status'].isin(['Trip Confirmed', 'Cancelled'])
    ]['booking_id'].nunique()
    print(f"Trip Completed count: {trip_completed}")

    # --- Subscription KPIs ---
    subscription_file = KpiDataUpload.objects.filter(
        file_type='subscription',
        uploaded_at__date=uploaded_at_date
    ).first()

    if subscription_file:
        sub_df = pd.read_excel(subscription_file.file.path, usecols=['mobile'], engine='openpyxl')
        sub_df['clean_phone'] = (
            sub_df['mobile'].astype(str)
            .str.replace(r'\s+', '', regex=True)
            .str.lstrip('0')
        )
        subscribed_driver_unique = sub_df['clean_phone'].nunique()
        no_of_subscription = sub_df.shape[0]
    else:
        subscribed_driver_unique = 0
        no_of_subscription = 0

    print(f"Subscribed Driver(Unique): {subscribed_driver_unique}")
    print(f"No of Subscription: {no_of_subscription}")

    # --- Active Driver from bid file ---
    active_driver_count = 0
    bid_file = KpiDataUpload.objects.filter(file_type='bid', uploaded_at__date=uploaded_at_date).first()

    if bid_file:
        bid_df = pd.read_excel(bid_file.file.path, engine='openpyxl')
        bid_df.columns = [c.strip() for c in bid_df.columns]

        phone_col_candidates = [c for c in bid_df.columns if 'phone' in c.lower()]
        if phone_col_candidates:
            phone_col = phone_col_candidates[0]
        elif bid_df.shape[1] == 1:
            phone_col = bid_df.columns[0]
        else:
            phone_col = None

        if phone_col:
            bid_df['clean_bid_phone'] = (
                bid_df[phone_col].astype(str)
                .str.replace(r'\s+', '', regex=True)
                .str.lstrip('0')
            )
            active_driver_count = bid_df['clean_bid_phone'].nunique()
        else:
            print("No phone column found in bid file.")

    print(f"Active Driver count: {active_driver_count}")

    # --- Driver KPIs ---
    driver_file = KpiDataUpload.objects.filter(file_type='driver', uploaded_at__date=uploaded_at_date).first()
    car_acquisition_count = 0
    approved_driver_count = 0

    if driver_file:
        driver_df = pd.read_excel(driver_file.file.path, usecols=['mobile', 'status'], engine='openpyxl')
        driver_df['mobile'] = driver_df['mobile'].astype(str).str.replace(r'\s+', '', regex=True).str.lstrip('0')
        driver_df['status'] = driver_df['status'].astype(str).str.strip()

        car_acquisition_count = driver_df['mobile'].count()
        approved_driver_count = driver_df[driver_df['status'].str.lower() == 'approved'].shape[0]

    print(f"Car Acquisition: {car_acquisition_count}")
    print(f"Approved Driver: {approved_driver_count}")

    # --- Total Subscription & Point KPIs ---
    total_sub_file = KpiDataUpload.objects.filter(
        file_type='total_sub_point',
        uploaded_at__date=uploaded_at_date
    ).first()

    subscription_amount = 0
    points = 0

    if total_sub_file:
        total_sub_df = pd.read_excel(total_sub_file.file.path, usecols=['kpi', 'amount'], engine='openpyxl')
        total_sub_df['kpi'] = total_sub_df['kpi'].astype(str).str.strip()
        total_sub_df['amount'] = pd.to_numeric(total_sub_df['amount'], errors='coerce').fillna(0)

        sub_amt_row = total_sub_df[total_sub_df['kpi'].str.lower() == 'subscription amount']
        if not sub_amt_row.empty:
            subscription_amount = int(sub_amt_row['amount'].iloc[0])

        points_row = total_sub_df[total_sub_df['kpi'].str.lower() == 'points']
        if not points_row.empty:
            points = int(points_row['amount'].iloc[0])

    print(f"Subscription Amount: {subscription_amount}")
    print(f"Points: {points}")

    # --- KPI rows ---
    kpi_rows = [
        {"KPI": "Car Acquisition", "Target": 0, "Achieved": car_acquisition_count, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Approved Driver", "Target": 0, "Achieved": approved_driver_count, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Active Driver", "Target": 0, "Achieved": active_driver_count, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Subscribed Driver(Unique)", "Target": 0, "Achieved": subscribed_driver_unique, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "No of Subscription", "Target": 0, "Achieved": no_of_subscription, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Subscription Amount", "Target": 0, "Achieved": subscription_amount, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Points", "Target": 0, "Achieved": points, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Trip Confirmed", "Target": 0, "Achieved": trip_confirmed, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0},
        {"KPI": "Trip Completed", "Target": 0, "Achieved": trip_completed, "Achieved_percent": 0,
         "Monthly_Target_Achievement": 0, "Monthly_Target": 0}
    ]

    # --- Monthly Target KPIs ---
    monthly_target_file = KpiDataUpload.objects.filter(
        file_type='monthlytarget',
        uploaded_at__date=uploaded_at_date
    ).first()

    if monthly_target_file:
        mt_df = pd.read_excel(monthly_target_file.file.path, usecols=['kpi', 'monthly_target'], engine='openpyxl')
        mt_df['kpi'] = mt_df['kpi'].astype(str).str.strip()
        mt_df['monthly_target'] = pd.to_numeric(mt_df['monthly_target'], errors='coerce').fillna(0)

        mt_dict = dict(zip(mt_df['kpi'], mt_df['monthly_target']))

        for row in kpi_rows:
            kpi_name = row['KPI']
            if kpi_name in mt_dict:
                row['Monthly_Target'] = mt_dict[kpi_name]

    # --- Calculate dynamic Target column using elapsed days ---
    day_of_month = uploaded_at_date.day
    total_days = calendar.monthrange(uploaded_at_date.year, uploaded_at_date.month)[1]
    days_elapsed_before = day_of_month - 1 if day_of_month > 1 else 1

    for row in kpi_rows:
        monthly_target = row.get('Monthly_Target', 0) or 0
        row['Target'] = round(monthly_target * (days_elapsed_before / total_days))
        row['Achieved'] = round(row.get('Achieved', 0))
        row['Monthly_Target'] = round(monthly_target)
        row['Achieved_percent'] = round((row['Achieved'] / row['Target']) * 100, 2) if row['Target'] else 0
        row['Monthly_Target_Achievement'] = round((row['Achieved'] / row['Monthly_Target']) * 100, 2) if row['Monthly_Target'] else 0

    print("KPI rows calculated with Target, Achieved %, and Monthly Target Achievement %")

    # --- Context for template ---
    context = {
        "title": f"KPI Report - {date}",
        "page_number": 1,
        "total_pages": 1,
        "kpi_rows": kpi_rows,
        "date": date,
        "visible_file_type_count": 8  # trip, testdata, subscription, bid, driver, total_sub_point, monthlytarget
    }

    return render(request, "tripdata/kpihome.html", context)

