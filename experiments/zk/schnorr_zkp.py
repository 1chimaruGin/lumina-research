"""
Schnorr Zero-Knowledge Proof of Knowledge of a Discrete Logarithm.

Peggy proves to Victor that she knows x such that y = g^x mod p,
without revealing x.

Protocol (3 moves: commit, challenge, respond):
  1. Peggy picks random r, sends commitment t = g^r mod p
  2. Victor sends random challenge c
  3. Peggy sends response s = r + c*x mod q
  4. Victor checks: g^s == t * y^c mod p

Why it's zero-knowledge:
  - r is random, so t reveals nothing about x
  - s = r + c*x is "blinded" by r, so it reveals nothing about x either
  - Yet only someone who knows x can produce a valid (t, s) pair
"""

import secrets
import hashlib


# A safe prime p where q = (p-1)/2 is also prime (RFC 5114 group, 2048-bit MODP).
# In real systems you'd use elliptic curves; we use plain modular arithmetic
# here so the math is fully visible.
P = int(
    "AD107E1E9123A9D0D660FAA79559C51FA20D64E5683B9FD1B54B1597B61D0A75"
    "E6FA141DF95A56DBAF9A3C407BA1DF15EB3D688A309C180E1DE6B85A1274A0A6"
    "6D3F8152AD6AC2129037C9EDEFDA4DF8D91E8FEF55B7394B7AD5B7D0B6C12207"
    "C9F98D11ED34DBF6C6BA0B2C8BBC27BE6A00E0A0B9C49708B3BF8A317091883"
    "681286130BC8985DB1602E714415D9330278273C7DE31EFDC7310F7121FD5A07"
    "415987D9ADC0A486DCDF93ACC44328387315D75E198C641A480CD86A1B9E587E"
    "8BE60E69CC928B2B9C52172E413042E9B23F10B0E16E79763C9B53DCF4BA80A2"
    "9E3FB73C16B8E75B97EF363E2FFA31F71CF9DE5384E71B81C0AC4DFFE0C10E64F",
    16,
)
Q = (P - 1) // 2
G = 2


def mod_exp(base: int, exp: int, mod: int) -> int:
    """Python's built-in pow handles modular exponentiation."""
    return pow(base, exp, mod)


def generate_keypair() -> tuple[int, int]:
    """Peggy picks a random secret x and publishes y = g^x mod p."""
    x = secrets.randbelow(Q - 1) + 1
    y = mod_exp(G, x, P)
    return x, y


def prover_commit() -> tuple[int, int]:
    """Step 1: Peggy picks random r, commits to t = g^r mod p."""
    r = secrets.randbelow(Q - 1) + 1
    t = mod_exp(G, r, P)
    return r, t


def verifier_challenge() -> int:
    """Step 2: Victor sends a random challenge c."""
    return secrets.randbelow(Q - 1) + 1


def prover_respond(r: int, c: int, x: int) -> int:
    """Step 3: Peggy computes s = r + c*x mod q."""
    return (r + c * x) % Q


def verifier_check(y: int, t: int, c: int, s: int) -> bool:
    """Step 4: Victor checks that g^s == t * y^c mod p."""
    left = mod_exp(G, s, P)
    right = (t * mod_exp(y, c, P)) % P
    return left == right


def run_interactive_proof() -> None:
    print("=" * 60)
    print("Schnorr Interactive ZK Proof")
    print("=" * 60)

    x, y = generate_keypair()
    print(f"\nPeggy's secret x:  {hex(x)[:40]}...")
    print(f"Public value y:    {hex(y)[:40]}...")
    print("(Victor sees y but NOT x)\n")

    print("Round 1: Peggy commits")
    r, t = prover_commit()
    print(f"  Random r:    {hex(r)[:40]}...")
    print(f"  Commitment t = g^r: {hex(t)[:40]}...")

    print("\nRound 2: Victor challenges")
    c = verifier_challenge()
    print(f"  Challenge c: {hex(c)[:40]}...")

    print("\nRound 3: Peggy responds")
    s = prover_respond(r, c, x)
    print(f"  Response s = r + c*x mod q: {hex(s)[:40]}...")

    print("\nRound 4: Victor verifies")
    ok = verifier_check(y, t, c, s)
    print(f"  Check g^s == t * y^c mod p: {'PASSED' if ok else 'FAILED'}")

    print("\nNow let's try a cheater who doesn't know x:")
    fake_x = secrets.randbelow(Q - 1) + 1
    r2, t2 = prover_commit()
    c2 = verifier_challenge()
    s2 = prover_respond(r2, c2, fake_x)
    ok2 = verifier_check(y, t2, c2, s2)
    print(f"  Cheater's proof verifies?    {'YES (bug!)' if ok2 else 'NO (rejected)'}")


def fiat_shamir_proof(x: int, y: int) -> tuple[int, int]:
    """
    Non-interactive version: replace Victor's random challenge with
    a hash of the commitment. This turns the 3-move protocol into
    a single self-contained 'signature' anyone can verify.
    """
    r = secrets.randbelow(Q - 1) + 1
    t = mod_exp(G, r, P)
    c = int.from_bytes(
        hashlib.sha256(f"{y}|{t}".encode()).digest(),
        "big",
    ) % Q
    s = (r + c * x) % Q
    return t, s


def fiat_shamir_verify(y: int, t: int, s: int) -> bool:
    c = int.from_bytes(
        hashlib.sha256(f"{y}|{t}".encode()).digest(),
        "big",
    ) % Q
    return mod_exp(G, s, P) == (t * mod_exp(y, c, P)) % P


def run_non_interactive_proof() -> None:
    print("\n" + "=" * 60)
    print("Non-interactive variant (Fiat-Shamir)")
    print("=" * 60)
    x, y = generate_keypair()
    t, s = fiat_shamir_proof(x, y)
    print(f"\nProof = (t, s), two numbers, no back-and-forth")
    print(f"  t: {hex(t)[:40]}...")
    print(f"  s: {hex(s)[:40]}...")
    print(f"\nVerification: {'PASSED' if fiat_shamir_verify(y, t, s) else 'FAILED'}")

    print("\nTampering test: flip one bit of y...")
    fake_y = y ^ 1
    print(f"  Verifies against wrong y? "
          f"{'YES (bug!)' if fiat_shamir_verify(fake_y, t, s) else 'NO (rejected)'}")


if __name__ == "__main__":
    run_interactive_proof()
    run_non_interactive_proof()