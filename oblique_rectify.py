import cv2
import numpy as np

RATIO_APPLY_MIN = 1.08
RATIO_APPLY_MAX = 1.60
MIN_AREA_FRAC = 0.10
MAX_AREA_FRAC = 0.95
CENTER_BOX_FRAC = 0.60
MAX_RESIDUAL = 0.03
MAX_PIXEL_GROWTH = 2.0

MIN_CONTOUR_POINTS = 50


def _to_gray(img):
    if img is None:
        return None
    arr = np.asarray(img)
    if arr.size == 0:
        return None
    if arr.ndim == 2:
        return arr
    if arr.ndim == 3 and arr.shape[2] == 3:
        return cv2.cvtColor(arr, cv2.COLOR_BGR2GRAY)
    if arr.ndim == 3 and arr.shape[2] == 4:
        return cv2.cvtColor(arr, cv2.COLOR_BGRA2GRAY)
    return None


def _fit_to_ellipse(fit):
    (cx, cy), (w, h), theta = fit
    if w >= h:
        major, minor, phi = float(w), float(h), float(theta)
    else:
        major, minor, phi = float(h), float(w), float(theta) + 90.0
    phi %= 180.0
    return float(cx), float(cy), major, minor, phi


def _ellipse_residual(points, cx, cy, a, b, phi_deg):
    t = np.deg2rad(phi_deg)
    cos_t, sin_t = np.cos(t), np.sin(t)
    dx = points[:, 0] - cx
    dy = points[:, 1] - cy
    u = dx * cos_t + dy * sin_t
    v = -dx * sin_t + dy * cos_t
    r = np.sqrt((u / a) ** 2 + (v / b) ** 2)
    return float(np.mean(np.abs(r - 1.0)))


def fit_rim_ellipse(img):
    gray = _to_gray(img)
    if gray is None:
        return None
    height, width = gray.shape[:2]
    if height < 2 or width < 2:
        return None

    image_area = float(height * width)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 50, 150)
    kernel = np.ones((3, 3), dtype=np.uint8)
    edges = cv2.dilate(edges, kernel, iterations=1)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)

    image_cx = width / 2.0
    image_cy = height / 2.0
    half_w = CENTER_BOX_FRAC * width / 2.0
    half_h = CENTER_BOX_FRAC * height / 2.0

    best = None
    best_area = -1.0
    best_dist = float('inf')
    for contour in contours:
        if len(contour) < MIN_CONTOUR_POINTS:
            continue
        try:
            fit = cv2.fitEllipse(contour)
        except cv2.error:
            continue

        cx, cy, major, minor, phi = _fit_to_ellipse(fit)
        if not np.isfinite([cx, cy, major, minor, phi]).all():
            continue
        if major <= 0.0 or minor <= 0.0:
            continue

        a = major / 2.0
        b = minor / 2.0
        area = float(np.pi * a * b)
        area_frac = area / image_area
        if area_frac < MIN_AREA_FRAC or area_frac > MAX_AREA_FRAC:
            continue
        if abs(cx - image_cx) > half_w or abs(cy - image_cy) > half_h:
            continue

        points = contour.reshape(-1, 2).astype(np.float64)
        residual = _ellipse_residual(points, cx, cy, a, b, phi)
        if not np.isfinite(residual) or residual > MAX_RESIDUAL:
            continue

        dist = float(np.hypot(cx - image_cx, cy - image_cy))
        if dist < best_dist or (dist == best_dist and area > best_area):
            best_dist = dist
            best_area = area
            best = {
                'center': (cx, cy),
                'axes': (major, minor),
                'angle_deg': phi,
                'ratio': major / minor,
                'residual': residual,
            }

    return best


def _identity(reason, ratio=None):
    return {
        'applied': False,
        'reason': reason,
        'ratio': None if ratio is None else float(ratio),
        'H': None,
        'out_size': None,
    }


def rectify(img):
    ellipse = fit_rim_ellipse(img)
    if ellipse is None:
        return img, _identity('no_rim')

    ratio = ellipse['ratio']
    if not np.isfinite(ratio) or ratio <= 0.0:
        return img, _identity('no_rim')
    if ratio < RATIO_APPLY_MIN:
        return img, _identity('below_threshold', ratio)
    if ratio > RATIO_APPLY_MAX:
        return img, _identity('too_oblique', ratio)

    height, width = img.shape[:2]
    cx, cy = ellipse['center']
    phi = np.deg2rad(ellipse['angle_deg'])
    cos_p, sin_p = np.cos(phi), np.sin(phi)

    rotate = np.array([
        [cos_p, -sin_p, 0.0],
        [sin_p, cos_p, 0.0],
        [0.0, 0.0, 1.0],
    ])
    rotate_back = np.array([
        [cos_p, sin_p, 0.0],
        [-sin_p, cos_p, 0.0],
        [0.0, 0.0, 1.0],
    ])
    scale = np.array([
        [1.0, 0.0, 0.0],
        [0.0, ratio, 0.0],
        [0.0, 0.0, 1.0],
    ])
    to_center = np.array([
        [1.0, 0.0, cx],
        [0.0, 1.0, cy],
        [0.0, 0.0, 1.0],
    ])
    from_center = np.array([
        [1.0, 0.0, -cx],
        [0.0, 1.0, -cy],
        [0.0, 0.0, 1.0],
    ])
    transform = to_center @ rotate @ scale @ rotate_back @ from_center

    corners = np.array([
        [[0.0, 0.0]],
        [[float(width), 0.0]],
        [[float(width), float(height)]],
        [[0.0, float(height)]],
    ], dtype=np.float64)
    moved = cv2.perspectiveTransform(corners, transform).reshape(-1, 2)
    min_x = float(moved[:, 0].min())
    min_y = float(moved[:, 1].min())
    out_width = int(np.ceil(float(moved[:, 0].max()) - min_x))
    out_height = int(np.ceil(float(moved[:, 1].max()) - min_y))
    if out_width <= 0 or out_height <= 0:
        return img, _identity('no_rim')

    if out_width * out_height > MAX_PIXEL_GROWTH * float(width * height):
        return img, _identity('too_large', ratio)

    shift = np.array([
        [1.0, 0.0, -min_x],
        [0.0, 1.0, -min_y],
        [0.0, 0.0, 1.0],
    ])
    homography = shift @ transform

    out = cv2.warpPerspective(
        img, homography, (out_width, out_height),
        flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE,
    )
    # ponytail: 正射影の近似（アフィン変換）なので、強い透視は残る。透視も補正するなら、pose の4点や縁の点から単応性を推定する
    info = {
        'applied': True,
        'reason': 'applied',
        'ratio': float(ratio),
        'H': homography.tolist(),
        'out_size': [out_width, out_height],
    }
    return out, info
