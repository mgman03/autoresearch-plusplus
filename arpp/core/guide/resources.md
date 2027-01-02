# Running tests on other computers

The human can let you use places outside your own session: this computer, a cloud machine, a cluster. The start of
your session says which. You never need (or get) a login: you hand in a folder, arpp runs it and brings the results back.

1. Make a folder in your workspace with everything the test needs and a `run.sh`. Nothing outside the folder exists
   there; links are left out. Cloud and cluster are Linux x86: compile inside run.sh.
2. Write results into `out/`, line by line, so that unfinished ones are usable too. What run.sh prints is in `out/run.log`.
3. `arpp run FOLDER --cores 4 --hours 2` (`--on NAME` for a certain place). Say honestly how many processes it uses at once.
   After `--hours` it is ended. A copy is taken, so you can go on working in the folder.
4. `arpp runs` lists your tests, `arpp runs r12 --wait` waits for one (and ends early when a message for you comes in), `arpp runs r12 --stop` stops it.
   Results: `.arpp/runs/r12/out/`, renewed while it runs.

Several tests run side by side as long as cores are free. First hand in a one-minute check, then the real test. Let long
tests save what they have, and able to go on from it: a place can end a test early. No network use, no keys in the folder.
