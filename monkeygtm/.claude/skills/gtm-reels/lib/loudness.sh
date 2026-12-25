# usage: norm.sh file.mp4  -> brings integrated loudness to ~-18 LUFS, peak <= -1 dB, video copied
f="$1"
I=$(ffmpeg -hide_banner -i "$f" -af ebur128 -f null - 2>&1 | grep -E "^\s+I:" | tail -1 | awk '{print $2}')
G=$(python -c "print(round(-18-($I),1))")
ffmpeg -y -loglevel error -i "$f" -c:v copy -af "volume=${G}dB,alimiter=limit=0.89:level=disabled" -c:a aac -b:a 192k "${f%.mp4}.tmp.mp4" && mv "${f%.mp4}.tmp.mp4" "$f"
echo "$f was $I, gain $G"; ffmpeg -hide_banner -i "$f" -af ebur128=peak=true -f null - 2>&1 | grep -E "^\s+(I:|Peak:)" | tail -2
