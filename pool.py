"""Server-side billiards physics. Deterministic (no randomness), so both players always see the same shot.
Table 800 x 400, ball radius 11, six pockets. Ball 0 is the cue ball, balls 1..9 are the object balls (diamond rack)."""
import math

W, H, R = 800.0, 400.0, 11.0
POCKETS = [(0, 0, 25), (W / 2, 0, 22), (W, 0, 25), (0, H, 25), (W / 2, H, 22), (W, H, 25)]
DT, REC, MAXT = 1 / 240, 8, 20.0          # physics step, record every 8th step (30 fps), longest shot in seconds
DECEL, DRAG, E_BALL, E_WALL, VMIN, VMAX = 190.0, 0.35, 0.95, 0.78, 3.0, 1100.0
HEAD = (200.0, 200.0)

def rack():
    """{id: [x, y]} for the cue ball and the 9 object balls."""
    gap = 2 * R + 0.6; dx = gap * math.sqrt(3) / 2; x0 = 560.0
    rows = [[1], [2, 3], [4, 9, 5], [6, 7], [8]]
    balls = {0: [HEAD[0], HEAD[1]]}
    for r, row in enumerate(rows):
        for k, b in enumerate(row): balls[b] = [x0 + r * dx, H / 2 + (k - (len(row) - 1) / 2) * gap]
    return balls

def free_spot(balls, x, y):
    """True when a cue ball centred at (x, y) fits on the table and touches no other ball."""
    if not (R <= x <= W - R and R <= y <= H - R): return False
    return all(math.hypot(x - p[0], y - p[1]) >= 2 * R + 0.5 for b, p in balls.items() if b != 0)

def simulate(balls, angle, power):
    """Hit the cue ball. balls = {id: [x, y]} of the balls still on the table. Returns (balls_after, frames, pocketed ids in order).
    Each frame is a flat list [x0, y0, x1, y1, ...] for ids 0..9 (-1 = off the table)."""
    pos = {b: [float(p[0]), float(p[1])] for b, p in balls.items()}
    vel = {b: [0.0, 0.0] for b in pos}
    v0 = 80.0 + (VMAX - 80.0) * max(0.0, min(1.0, power))
    vel[0] = [math.cos(angle) * v0, math.sin(angle) * v0]
    out = []
    snap = lambda: [round(pos[b][c], 1) if b in pos else -1 for b in range(10) for c in (0, 1)]
    frames, still = [snap()], 0
    for step in range(int(MAXT / DT)):
        for b in pos:
            p, v = pos[b], vel[b]; p[0] += v[0] * DT; p[1] += v[1] * DT
            sp = math.hypot(v[0], v[1])
            if sp:
                ns = max(0.0, sp - DECEL * DT - DRAG * sp * DT); k = ns / sp; v[0] *= k; v[1] *= k
                if ns < 1.5: v[0] = v[1] = 0.0
        for b in list(pos):  # pockets first, so a ball near a corner drops instead of bouncing
            for px, py, pr in POCKETS:
                if math.hypot(pos[b][0] - px, pos[b][1] - py) < pr:
                    out.append(b); del pos[b], vel[b]; break
        for b, p in pos.items():
            v = vel[b]
            if p[0] < R: p[0], v[0] = R, abs(v[0]) * E_WALL
            elif p[0] > W - R: p[0], v[0] = W - R, -abs(v[0]) * E_WALL
            if p[1] < R: p[1], v[1] = R, abs(v[1]) * E_WALL
            elif p[1] > H - R: p[1], v[1] = H - R, -abs(v[1]) * E_WALL
        ids = sorted(pos)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, c = ids[i], ids[j]; dx, dy = pos[c][0] - pos[a][0], pos[c][1] - pos[a][1]; d2 = dx * dx + dy * dy
                if d2 >= 4 * R * R: continue
                d = math.sqrt(d2) or 1e-9; nx, ny = dx / d, dy / d; over = (2 * R - d) / 2
                pos[a][0] -= nx * over; pos[a][1] -= ny * over; pos[c][0] += nx * over; pos[c][1] += ny * over
                vn = (vel[a][0] - vel[c][0]) * nx + (vel[a][1] - vel[c][1]) * ny
                if vn > 0:
                    j_ = (1 + E_BALL) * vn / 2
                    vel[a][0] -= j_ * nx; vel[a][1] -= j_ * ny; vel[c][0] += j_ * nx; vel[c][1] += j_ * ny
        if step % REC == 0: frames.append(snap())
        moving = any(math.hypot(*v) > VMIN for v in vel.values())
        still = 0 if moving else still + 1
        if still >= 60: break
    frames.append(snap())
    return {b: [round(p[0], 2), round(p[1], 2)] for b, p in pos.items()}, frames, out
