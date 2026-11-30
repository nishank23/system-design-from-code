# Conditional resolution check

Written after observing the low-load CPU counter and before any saturation ramp. Early low-load estimates imply the original 400-rps spacing could hide both breakpoints below its first step.

Complete and publish both original arms first. Only if both arms have median first failure at 400, repeat the same baseline and doubled quota with 40, 80, …, 400 rps (40-rps warm-up, same step duration, break conditions, replicates and attribution rules). Publish both arms, including any unreliability. Separately call the intervention helpful on this finer grid if both medians are reliable and at least one 40-rps step apart in the predicted direction. Never substitute these results for the original scores.
