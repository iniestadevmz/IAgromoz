"""
Previsão do tempo por coordenadas (MET Norway, Locationforecast 2.0).

- Grátis, também para uso comercial (licença CC BY 4.0): a resposta da IA
  cita "MET Norway".
- Os termos obrigam a identificar a app no User-Agent, com um contacto
  (settings.METNO_USER_AGENT). Sem ele, o serviço não é chamado.
- Fora da região nórdica, cada previsão tem de ficar guardada pelo menos 3 h:
  guarda-se na cache por quadrado de ~1 km (coordenadas com 2 casas
  decimais), que também partilha a previsão entre vizinhos.

O texto devolvido é curto de propósito: vai para a IA e cada linha são tokens.
"""
import logging
from collections import Counter
from datetime import datetime, timedelta

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)

URL = 'https://api.met.no/weatherapi/locationforecast/2.0/complete'
CACHE_SECONDS = 3 * 60 * 60
MAX_DAYS = 7

# symbol_code do MET Norway (sem _day/_night) -> português
SYMBOLS = [
    ('thunder', 'trovoada'),
    ('heavyrain', 'chuva forte'),
    ('heavysleet', 'chuva forte'),
    ('lightrain', 'chuva fraca'),
    ('rain', 'chuva'),
    ('sleet', 'chuva'),
    ('snow', 'neve'),
    ('fog', 'nevoeiro'),
    ('partlycloudy', 'parcialmente nublado'),
    ('cloudy', 'nublado'),
    ('fair', 'pouco nublado'),
    ('clearsky', 'céu limpo'),
]


class WeatherUnavailable(Exception):
    pass


def round_coords(lat, lon):
    """Valida e arredonda para ~1 km. Levanta ValueError se não servem."""
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError('coordenadas fora dos limites')
    return round(lat, 2), round(lon, 2)


def _symbol_pt(code):
    code = (code or '').split('_')[0]
    for key, label in SYMBOLS:
        if key in code:
            return label
    return code or 'sem informação'


def _fetch(lat, lon):
    agent = getattr(settings, 'METNO_USER_AGENT', '')
    if not agent:
        raise WeatherUnavailable('METNO_USER_AGENT não configurado')
    key = f'metno:{lat:.2f}:{lon:.2f}'
    data = cache.get(key)
    if data is not None:
        return data
    try:
        r = requests.get(URL, params={'lat': f'{lat:.2f}', 'lon': f'{lon:.2f}'},
                         headers={'User-Agent': agent}, timeout=8)
        r.raise_for_status()
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        logger.error('MET Norway falhou para %s,%s: %s', lat, lon, e)
        raise WeatherUnavailable(str(e)) from e
    cache.set(key, data, CACHE_SECONDS)
    return data


def _parse_time(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00'))


def summarize(data, days=3, now=None):
    """Resumo em texto: condições de agora e um resumo por dia."""
    days = max(1, min(int(days or 3), MAX_DAYS))
    now = now or timezone.now()
    series = data.get('properties', {}).get('timeseries', [])
    if not series:
        raise WeatherUnavailable('previsão vazia')

    first = series[0]['data']
    inst = first['instant']['details']
    nxt = first.get('next_1_hours') or first.get('next_6_hours') or {}
    lines = ['Agora: ' + ', '.join(filter(None, [
        f"{inst['air_temperature']:.0f} °C" if 'air_temperature' in inst else None,
        f"humidade {inst['relative_humidity']:.0f}%" if 'relative_humidity' in inst else None,
        f"vento {inst['wind_speed'] * 3.6:.0f} km/h" if 'wind_speed' in inst else None,
        f"nuvens {inst['cloud_area_fraction']:.0f}%" if 'cloud_area_fraction' in inst else None,
        f"UV {inst['ultraviolet_index_clear_sky']:.0f}" if 'ultraviolet_index_clear_sky' in inst else None,
        _symbol_pt(nxt.get('summary', {}).get('symbol_code')) if nxt else None,
    ]))]

    today = timezone.localtime(now).date()
    by_day = {}
    covered_until = None
    for entry in series:
        t = _parse_time(entry['time'])
        day = timezone.localtime(t).date()
        if day >= today + timedelta(days=days):
            break
        d = by_day.setdefault(day, {'temps': [], 'hum': [], 'wind': [], 'clouds': [],
                                    'uv': [], 'rain': 0.0, 'symbols': Counter()})
        det = entry['data']['instant']['details']
        for field, out in (('air_temperature', 'temps'), ('relative_humidity', 'hum'),
                           ('wind_speed', 'wind'), ('cloud_area_fraction', 'clouds'),
                           ('ultraviolet_index_clear_sky', 'uv')):
            if field in det:
                d[out].append(det[field])
        # Chuva: as entradas passam de 1 em 1 h para 6 em 6 h; somar só o que
        # ainda não foi contado, para não duplicar.
        for block, hours in (('next_1_hours', 1), ('next_6_hours', 6)):
            b = entry['data'].get(block)
            if b:
                if covered_until is None or t >= covered_until:
                    d['rain'] += b.get('details', {}).get('precipitation_amount', 0) or 0
                    covered_until = t + timedelta(hours=hours)
                d['symbols'][_symbol_pt(b.get('summary', {}).get('symbol_code'))] += hours
                break

    weekdays = ['seg', 'ter', 'qua', 'qui', 'sex', 'sáb', 'dom']
    for day in sorted(by_day):
        d = by_day[day]
        if not d['temps']:
            continue
        parts = [f"{min(d['temps']):.0f}–{max(d['temps']):.0f} °C",
                 f"chuva {d['rain']:.1f} mm"]
        if d['hum']:
            parts.append(f"humidade {min(d['hum']):.0f}–{max(d['hum']):.0f}%")
        if d['wind']:
            parts.append(f"vento até {max(d['wind']) * 3.6:.0f} km/h")
        if d['clouds']:
            parts.append(f"nuvens {sum(d['clouds']) / len(d['clouds']):.0f}% (média)")
        if d['uv']:
            parts.append(f"UV máx. {max(d['uv']):.0f}")
        if d['symbols']:
            parts.append(d['symbols'].most_common(1)[0][0])
        lines.append(f"{weekdays[day.weekday()]} {day:%d/%m}: " + ', '.join(parts))
    lines.append('Fonte: MET Norway (previsão por coordenadas).')
    return '\n'.join(lines)


def forecast_text(lat, lon, days=3, now=None):
    return summarize(_fetch(lat, lon), days, now)
