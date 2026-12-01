"""Train a person from a video (and/or photos): extract distinct faces, add variations, save ~500 samples.

Usage: python enroll_video.py VIDEO "Full Name" [--code ID] [--target 500] [--photos a.jpg b.jpg ...]
Use "-" as VIDEO to train from photos only. Re-using an ID replaces that person's samples.
"""
import argparse
import itertools

import cv2

from core import FaceEngine, Store, train_person, video_frames

ap = argparse.ArgumentParser()
ap.add_argument("video")
ap.add_argument("name")
ap.add_argument("--code", default=None)
ap.add_argument("--target", type=int, default=500, help="samples to build (default 500)")
ap.add_argument("--photos", nargs="*", default=[], help="extra photos of the same person")
ap.add_argument("--no-augment", action="store_true", help="only use real frames, no lighting/blur variations")
ap.add_argument("--min-face", type=int, default=80, help="min face width in px")
args = ap.parse_args()

sources = []
if args.video != "-":
    sources.append(video_frames(args.video))
imgs = [cv2.imread(p) for p in args.photos]
sources.append(i for i in imgs if i is not None)

shown = [-1]


def progress(frac, msg):
    step = int(frac * 10)
    if step != shown[0] or msg == "Done":
        shown[0] = step
        print(f"  {frac * 100:3.0f}%  {msg}")


stats = train_person(FaceEngine(score_threshold=0.7), Store(), args.name, args.code, itertools.chain(*sources),
                     target=args.target, min_face=args.min_face, augment=not args.no_augment, progress=progress)
print(f"Trained '{args.name}': {stats['saved']} samples ({stats['real']} real + {stats['augmented']} variations) "
      f"from {stats['frames_scanned']} frames/photos. Crops in {stats['folder']}")
