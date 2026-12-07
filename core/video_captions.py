"""Position ASS captions around text embedded in the lower part of a video."""
import bisect


HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,38,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,2,1,2,50,50,32,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def text_changes(path, cues):
    import av
    from rapidocr_onnxruntime import RapidOCR

    detector = RapidOCR()
    changes = []
    visible = False
    next_sample = 0
    index = 0
    with av.open(str(path)) as video:
        stream = video.streams.video[0]
        stream.thread_type = "AUTO"
        origin = (video.start_time or 0) / av.time_base
        for frame in video.decode(stream):
            if frame.time is None:
                continue
            ms = round((frame.time - origin) * 1000)
            if ms < next_sample:
                continue
            while index < len(cues) and cues[index][1] <= ms:
                index += 1
            if index == len(cues):
                break
            if ms < cues[index][0] - 250:
                continue
            next_sample = ms + 480
            height = round(768 * frame.height / frame.width)
            image = frame.reformat(width=768, height=height, format="bgr24").to_ndarray()
            boxes, _ = detector.text_detector(image[int(height * .69):].copy())
            # Ignore small corner logos and isolated narrow marks.
            found = False
            for box in boxes if boxes is not None else ():
                left, right = min(point[0] for point in box), max(point[0] for point in box)
                if right - left >= 48 and left < 510 and right > 258:
                    found = True
                    break
            if found != visible:
                changes.append(max(0, ms - 240))
                visible = found
    return changes


def stamp(ms):
    seconds, fraction = divmod(round(ms / 10), 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}.{fraction:02}"


def positioned_subtitles(path, cues):
    changes = text_changes(path, cues)
    lines = [HEADER]
    for start, end, text in cues:
        text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
        index = bisect.bisect_right(changes, start)
        for boundary in changes[index:bisect.bisect_left(changes, end)] + [end]:
            alignment = r"{\an8}" if index % 2 else ""
            if stamp(start) != stamp(boundary):
                lines.append(f"Dialogue: 0,{stamp(start)},{stamp(boundary)},Default,,0,0,0,,{alignment}{text}\n")
            start = boundary
            index += 1
    return "".join(lines)
