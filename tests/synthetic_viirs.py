"""Invented FIRMS rows covering sensor, confidence, time, and geographic boundaries."""

VIIRS_CSV = b"""latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight
25.93106,49.70069,341.2,0.42,0.38,2026-10-01,0042,N20,VIIRS,n,2.0NRT,298.1,8.4,N
25.93200,49.70100,359.7,0.43,0.38,2026-10-01,0042,N20,VIIRS,h,2.0NRT,301.2,14.8,N
25.93300,49.70200,323.9,0.42,0.38,2026-10-01,0042,N20,VIIRS,l,2.0NRT,293.3,0.0,N
24.00000,38.00000,330.4,0.40,0.37,2026-10-01,1210,N20,VIIRS,n,2.0NRT,295.6,2.2,D
"""
