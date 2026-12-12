
## Arithmetic with powers

This goal mixes `/`, `%` or powers with a variable exponent. What usually works:

- **Generalise the power.** Prove the statement for any `B` with `0 < B` (or `1 < B`) in place of `2 ^ t`,
  then use it at `2 ^ t` (`positivity` gives `0 < 2 ^ t`); first write `2 ^ (k * t)` as `(2 ^ t) ^ k`
  (`pow_mul'`).
- **Work with digits.** Write the number as `x1 * B ^ 3 + x2 * B ^ 2 + x3 * B + x4` with every `xi < B` (or
  `Nat.ofDigits B [x4, x3, x2, x1]`) and compute `/` and `%` one digit at a time.
- **Lemmas and tactics:** `Nat.div_add_mod`, `Nat.add_mul_div_left`, `Nat.mul_add_mod`,
  `Nat.add_mul_mod_self_left`, `Nat.div_div_eq_div_mul`, `Nat.mod_mod_of_dvd`; `nlinarith`, `positivity`,
  and `omega` once the power is a variable.

