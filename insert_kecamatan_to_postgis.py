import geopandas as gpd
import psycopg2
from psycopg2 import sql
from shapely import wkb
from shapely.geometry import Polygon, MultiPolygon
from shapely.ops import unary_union
import math

# Database connection parameters
DB_CONFIG = {
    'host': '100.121.74.2',
    'database': 'geo',
    'user': 'jailbreak',
    'password': 'Biasawae123!',
    'port': 5432
}

# Table name in PostGIS
TABLE_NAME = 'kecamatan'

# Shapefile path
SHAPEFILE_PATH = 'BATAS WILAYAH KELURAHAN-DESA 10K/Batas_Wilayah_KelurahanDesa_10K_AR.shp'


EARTH_CIRCUMFERENCE = 40075016.686  # meters (Web Mercator)
TILE_SIZE = 256  # pixels

def lon_to_m(lon):
    return lon * 20037508.34 / 180

def lat_to_m(lat):
    lat = max(min(lat, 89.9999), -89.9999)  # avoid infinity at poles
    rad = math.radians(lat)
    return math.log(math.tan(math.pi / 4 + rad / 2)) * 6378137.0

def get_zoom_and_centroid(geom, map_width_px=1024):
    # Normalize geometry
    if isinstance(geom, Polygon):
        geom = MultiPolygon([geom])

    # Get bounds in lon/lat
    minx, miny, maxx, maxy = geom.bounds

    # Convert to meters (Web Mercator)
    width_m = abs(lon_to_m(maxx) - lon_to_m(minx))
    height_m = abs(lat_to_m(maxy) - lat_to_m(miny))

    # Calculate zoom levels for width and height
    zoom_width = math.log2(EARTH_CIRCUMFERENCE / (width_m / map_width_px))
    zoom_height = math.log2(EARTH_CIRCUMFERENCE / (height_m / map_width_px))

    # Centroid
    centroid = geom.centroid
    lon, lat = centroid.x, centroid.y

    return {
        "centroid_lon": lon,
        "centroid_lat": lat,
        "zoom_width": round(zoom_width, 2),
        "zoom_height": round(zoom_height, 2),
        "best_zoom": round(min(zoom_width, zoom_height), 2)
    }


def create_table(conn):
    """Create the table in PostGIS if it doesn't exist"""
    create_table_query = f"""
    CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
        id SERIAL PRIMARY KEY,
        kd_propinsi VARCHAR(10),
        kd_kabupaten VARCHAR(10),
        kd_kecamatan VARCHAR(10),
        nm_kecamatan VARCHAR(255),
        geom GEOMETRY(GEOMETRY, 4326),
        centroid GEOMETRY(POINT, 4326),
        zoom_width DOUBLE PRECISION,
        zoom_height DOUBLE PRECISION,
        best_zoom INTEGER
    );
    
    CREATE INDEX IF NOT EXISTS idx_{TABLE_NAME}_geom ON {TABLE_NAME} USING GIST (geom);
    CREATE INDEX IF NOT EXISTS idx_{TABLE_NAME}_centroid ON {TABLE_NAME} USING GIST (centroid);
    """
    
    with conn.cursor() as cur:
        cur.execute(create_table_query)
    conn.commit()
    print(f"Table {TABLE_NAME} created successfully")


def insert_kecamatan_to_postgis():
    """Main function to insert kecamatan data into PostGIS by grouping kelurahan geometries"""
    
    # Read the shapefile
    print(f"Reading shapefile: {SHAPEFILE_PATH}")
    gdf = gpd.read_file(SHAPEFILE_PATH)
    
    # Display available columns
    print(f"Available columns in shapefile: {list(gdf.columns)}")
    print(f"Total kelurahan features: {len(gdf)}")
    
    # Ensure the data is in WGS84 (EPSG:4326)
    if gdf.crs.to_epsg() != 4326:
        print(f"Reprojecting from {gdf.crs} to EPSG:4326")
        gdf = gdf.to_crs(epsg=4326)
    
    # Group by kecamatan code (KDCPUM) and aggregate
    print("Grouping and merging geometries by KDCPUM...")
    
    # Get first occurrence of each field for grouping
    kecamatan_grouped = gdf.groupby('KDCPUM').agg({
        'KDPPUM': 'first',  # kd_propinsi
        'KDPKAB': 'first',  # kd_kabupaten
        'KDCPUM': 'first',  # kd_kecamatan
        'WADMKC': 'first',  # nm_kecamatan (nama kecamatan)
        'geometry': lambda x: unary_union(x.tolist())  # merge all geometries
    }).reset_index(drop=True)
    
    print(f"Total kecamatan after grouping: {len(kecamatan_grouped)}")
    
    # Connect to PostgreSQL
    print("Connecting to PostgreSQL...")
    conn = psycopg2.connect(**DB_CONFIG)
    
    try:
        # Create table
        create_table(conn)
        
        # Prepare insert query
        insert_query = f"""
        INSERT INTO {TABLE_NAME} 
        (kd_propinsi, kd_kabupaten, kd_kecamatan, nm_kecamatan,
         geom, centroid, zoom_width, zoom_height, best_zoom)
        VALUES (%s, %s, %s, %s, ST_SetSRID(ST_GeomFromWKB(%s), 4326), ST_SetSRID(ST_GeomFromWKB(%s), 4326), %s, %s, %s)
        """
        
        # Insert data row by row
        with conn.cursor() as cur:
            for idx, row in kecamatan_grouped.iterrows():
                # Extract data
                kd_propinsi = str(row.get('KDPPUM', ''))
                kd_kabupaten = str(row.get('KDPKAB', ''))
                kd_kecamatan = str(row.get('KDCPUM', ''))
                nm_kecamatan = str(row.get('WADMKC', ''))
                
                # Get merged geometry
                geom = row['geometry']
                
                # Convert geometry to WKB
                geom_wkb = wkb.dumps(geom)
                
                # Calculate centroid
                centroid = geom.centroid
                centroid_wkb = wkb.dumps(centroid)
                
                # Calculate zoom parameters
                metrics = get_zoom_and_centroid(geom, map_width_px=1024)
                
                # Insert into database
                cur.execute(insert_query, (
                    kd_propinsi,
                    kd_kabupaten,
                    kd_kecamatan,
                    nm_kecamatan,
                    geom_wkb,
                    centroid_wkb,
                    metrics["zoom_width"],
                    metrics["zoom_height"],
                    metrics["best_zoom"]
                ))
                
                if (idx + 1) % 10 == 0: 
                    print(f"Processed {idx + 1}/{len(kecamatan_grouped)} kecamatan")
                    conn.commit()
            
            # Final commit
            conn.commit()
            print(f"Successfully inserted {len(kecamatan_grouped)} kecamatan into {TABLE_NAME}")
    
    except Exception as e:
        conn.rollback()
        print(f"Error: {e}")
        raise
    
    finally:
        conn.close()
        print("Database connection closed")


if __name__ == "__main__":
    print("Starting kecamatan aggregation and PostGIS import...")
    insert_kecamatan_to_postgis()
    print("Import completed!")
