CREATE TABLE stations (id integer PRIMARY KEY, elevation integer, forecast jsonb);
INSERT INTO stations
SELECT station, station % 1800, jsonb_agg(jsonb_build_object(
    'hour', h, 'temp_c', (station * h % 370) / 10.0, 'rh', (station + h) % 100,
    'wind_kmh', (station + h * 2) % 51, 'summary', 'variable clouds') ORDER BY h)
FROM generate_series(1, 2000) station CROSS JOIN generate_series(1, 48) h GROUP BY station;
ANALYZE stations;
