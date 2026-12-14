import sqlite3
import os

path = "darts_local.db"
conn = sqlite3.connect(path)
tables = [row[0] for row in conn.execute("select name from sqlite_master where type='table'")]
print("tables:", tables)
if "calibration_profiles" in tables:
    print("calibrations:", conn.execute("select camera_id, name from calibration_profiles").fetchall())
if "dart_throws" in tables:
    print("throws:", conn.execute("select count(*) from dart_throws").fetchone()[0])
conn.close()
