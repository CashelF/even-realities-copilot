package com.eddie.evencompanion.service

import android.content.Context
import android.content.ContentValues
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import android.net.Uri
import android.os.Environment
import android.provider.MediaStore
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.io.OutputStream
import java.text.SimpleDateFormat
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Date
import java.util.Locale
import com.eddie.evencompanion.cpp.Cpp

object GlassesCaptureRecorder {
    private const val SAMPLE_RATE = 16000
    private const val CHANNEL_COUNT = 1
    private const val BITS_PER_SAMPLE = 16
    private const val CAPTURE_STARTUP_TRIM_MS = 200
    private const val BYTES_PER_SAMPLE_FRAME = CHANNEL_COUNT * BITS_PER_SAMPLE / 8
    private const val CAPTURE_STARTUP_TRIM_BYTES =
        SAMPLE_RATE * BYTES_PER_SAMPLE_FRAME * CAPTURE_STARTUP_TRIM_MS / 1000

    private lateinit var appContext: Context
    private var lc3TempFile: File? = null
    private var lc3Stream: FileOutputStream? = null
    private var recordingStartedAtMs: Long = 0L
    private var lc3BytesWritten: Long = 0L
    private var pcmBytesWritten: Long = 0L

    @Volatile
    var isRecording: Boolean = false
        private set

    fun init(context: Context) {
        appContext = context.applicationContext
    }

    @Synchronized
    fun start(): Boolean {
        if (::appContext.isInitialized.not()) {
            android.util.Log.i("GlanceAssistant", "Recorder start failed: appContext not initialized")
            return false
        }
        if (isRecording) {
            android.util.Log.i("GlanceAssistant", "Recorder start ignored: already recording")
            return true
        }

        val captureDir = File(appContext.cacheDir, "capture-temp").apply { mkdirs() }
        lc3TempFile = File(captureDir, "capture_tmp.lc3")
        lc3Stream = FileOutputStream(lc3TempFile, false)
        recordingStartedAtMs = System.currentTimeMillis()
        lc3BytesWritten = 0L
        pcmBytesWritten = 0L
        isRecording = true
        android.util.Log.i("GlanceAssistant", "Recorder started")
        return true
    }

    @Synchronized
    fun appendLc3Data(lc3Data: ByteArray) {
        if (!isRecording) {
            return
        }
        if (lc3BytesWritten == 0L) {
            android.util.Log.i("GlanceAssistant", "LC3 stream started: first chunk bytes=${lc3Data.size}")
        }
        lc3Stream?.write(lc3Data)
        lc3BytesWritten += lc3Data.size.toLong()
    }

    @Synchronized
    fun stopAndSave(): Map<String, Any> {
        if (!isRecording) {
            android.util.Log.i("GlanceAssistant", "Recorder stopAndSave ignored: not recording")
            return mapOf("success" to false)
        }

        isRecording = false
        lc3Stream?.flush()
        lc3Stream?.close()
        lc3Stream = null

        val fileName = "capture_${
            SimpleDateFormat("yyyyMMdd_HHmmss", Locale.UK).format(Date())
        }.wav"
        val lc3File = lc3TempFile ?: return mapOf("success" to false)
        val pcmData = decodeLc3Recording(lc3File) ?: run {
            lc3File.delete()
            lc3TempFile = null
            return mapOf("success" to false)
        }
        pcmBytesWritten = pcmData.size.toLong()

        val savedLocation = saveWaveToPublicRecordings(
            pcmData = pcmData,
            fileName = fileName,
        ) ?: run {
            lc3File.delete()
            lc3TempFile = null
            return mapOf("success" to false)
        }

        lc3File.delete()
        lc3TempFile = null

        return mapOf(
            "success" to true,
            "path" to savedLocation.toString(),
            "fileName" to fileName,
            "lc3Bytes" to lc3BytesWritten,
            "pcmBytes" to pcmBytesWritten,
            "durationMs" to (System.currentTimeMillis() - recordingStartedAtMs),
        )
    }

    @Synchronized
    fun stopToTemp(preserveLc3: Boolean = false): Map<String, Any> {
        if (!isRecording) {
            android.util.Log.i("GlanceAssistant", "Recorder stopToTemp ignored: not recording")
            return mapOf("success" to false)
        }

        isRecording = false
        lc3Stream?.flush()
        lc3Stream?.close()
        lc3Stream = null

        val lc3File = lc3TempFile ?: return mapOf("success" to false)
        val pcmData = decodeLc3Recording(lc3File) ?: run {
            lc3File.delete()
            lc3TempFile = null
            return mapOf("success" to false)
        }
        pcmBytesWritten = pcmData.size.toLong()
        val tempDir = File(appContext.cacheDir, "chat-temp").apply { mkdirs() }
        val fileName = "chat_${
            SimpleDateFormat("yyyyMMdd_HHmmss", Locale.UK).format(Date())
        }.wav"
        val wavFile = File(tempDir, fileName)
        val lc3DebugFile = if (preserveLc3) {
            File(tempDir, fileName.removeSuffix(".wav") + ".lc3")
        } else {
            null
        }

        return try {
            FileOutputStream(wavFile, false).use { output ->
                writeWaveBytes(pcmData, output)
            }
            if (lc3DebugFile != null) {
                lc3File.copyTo(lc3DebugFile, overwrite = true)
            }
            lc3File.delete()
            lc3TempFile = null

            val response = mutableMapOf<String, Any>(
                "success" to true,
                "localPath" to wavFile.absolutePath,
                "fileName" to fileName,
                "lc3Bytes" to lc3BytesWritten,
                "pcmBytes" to pcmBytesWritten,
                "durationMs" to (System.currentTimeMillis() - recordingStartedAtMs),
            )
            if (lc3DebugFile != null) {
                response["lc3LocalPath"] = lc3DebugFile.absolutePath
                response["lc3FileName"] = lc3DebugFile.name
            }
            response
        } catch (e: Exception) {
            android.util.Log.w("GlanceAssistant", "Recorder stopToTemp failed", e)
            wavFile.delete()
            lc3DebugFile?.delete()
            lc3File.delete()
            lc3TempFile = null
            mapOf(
                "success" to false,
                "error" to (e.message ?: "temp capture failed"),
            )
        }
    }

    @Synchronized
    fun cancel() {
        isRecording = false
        android.util.Log.i("GlanceAssistant", "Recorder cancelled")
        lc3Stream?.flush()
        lc3Stream?.close()
        lc3Stream = null
        lc3TempFile?.delete()
        lc3TempFile = null
        lc3BytesWritten = 0L
        pcmBytesWritten = 0L
        recordingStartedAtMs = 0L
    }

    fun compressWavToM4a(path: String, bitrate: Int): Map<String, Any> {
        val wavFile = File(path)
        if (!wavFile.exists()) {
            return mapOf(
                "success" to false,
                "error" to "wav file does not exist",
            )
        }

        val header = try {
            readWaveHeader(wavFile)
        } catch (e: Exception) {
            return mapOf(
                "success" to false,
                "error" to (e.message ?: "invalid wav"),
            )
        }

        val outputDir = File(appContext.cacheDir, "context-audio").apply { mkdirs() }
        val outputFile = File(
            outputDir,
            "context_${SimpleDateFormat("yyyyMMdd_HHmmss_SSS", Locale.UK).format(Date())}.m4a",
        )

        return try {
            encodePcmWaveToAacM4a(
                wavFile = wavFile,
                header = header,
                outputFile = outputFile,
                bitrate = bitrate.coerceIn(12000, 64000),
            )
            mapOf(
                "success" to true,
                "localPath" to outputFile.absolutePath,
                "fileName" to outputFile.name,
                "mimeType" to "audio/mp4",
                "bitrate" to bitrate.coerceIn(12000, 64000),
                "originalBytes" to wavFile.length(),
                "encodedBytes" to outputFile.length(),
            )
        } catch (e: Exception) {
            android.util.Log.w("GlanceAssistant", "compressWavToM4a failed", e)
            outputFile.delete()
            mapOf(
                "success" to false,
                "error" to (e.message ?: "audio compression failed"),
            )
        }
    }

    private fun saveWaveToPublicRecordings(pcmData: ByteArray, fileName: String): Uri? {
        val values = ContentValues().apply {
            put(MediaStore.MediaColumns.DISPLAY_NAME, fileName)
            put(MediaStore.MediaColumns.MIME_TYPE, "audio/wav")
            put(
                MediaStore.MediaColumns.RELATIVE_PATH,
                "${Environment.DIRECTORY_RECORDINGS}/Even Companion",
            )
            put(MediaStore.MediaColumns.IS_PENDING, 1)
        }

        val resolver = appContext.contentResolver
        val collection = MediaStore.Audio.Media.getContentUri(MediaStore.VOLUME_EXTERNAL_PRIMARY)
        val uri = resolver.insert(collection, values) ?: return null

        return try {
            resolver.openOutputStream(uri)?.use { output ->
                writeWaveBytes(
                    pcmData = pcmData,
                    output = output,
                    skipBytes = CAPTURE_STARTUP_TRIM_BYTES.toLong(),
                )
            } ?: throw IOException("Failed to open MediaStore output stream")

            values.clear()
            values.put(MediaStore.MediaColumns.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
            uri
        } catch (e: Exception) {
            resolver.delete(uri, null, null)
            null
        }
    }

    private fun writeWaveBytes(
        pcmData: ByteArray,
        output: OutputStream,
        skipBytes: Long = 0L,
    ) {
        val availableAudioLen = pcmData.size.toLong()
        val safeSkipBytes = skipBytes
            .coerceAtLeast(0L)
            .coerceAtMost(availableAudioLen)
            .let { it - (it % BYTES_PER_SAMPLE_FRAME) }
        val totalAudioLen = availableAudioLen - safeSkipBytes

        output.write(buildWaveHeader(totalAudioLen))
        output.write(pcmData, safeSkipBytes.toInt(), totalAudioLen.toInt())

        if (output is FileOutputStream) {
            output.fd.sync()
        }
    }

    private fun decodeLc3Recording(lc3File: File): ByteArray? {
        if (!lc3File.exists() || lc3File.length() <= 0L) {
            return ByteArray(0)
        }
        return try {
            Cpp.decodeLC3(lc3File.readBytes())
        } catch (e: Exception) {
            android.util.Log.w("GlanceAssistant", "LC3 recording decode failed", e)
            null
        }
    }

    private fun buildWaveHeader(totalAudioLen: Long): ByteArray {
        val totalDataLen = totalAudioLen + 36
        val byteRate = SAMPLE_RATE * CHANNEL_COUNT * BITS_PER_SAMPLE / 8
        val blockAlign = CHANNEL_COUNT * BITS_PER_SAMPLE / 8

        return ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN).apply {
            put("RIFF".toByteArray(Charsets.US_ASCII))
            putInt(totalDataLen.toInt())
            put("WAVE".toByteArray(Charsets.US_ASCII))
            put("fmt ".toByteArray(Charsets.US_ASCII))
            putInt(16)
            putShort(1)
            putShort(CHANNEL_COUNT.toShort())
            putInt(SAMPLE_RATE)
            putInt(byteRate)
            putShort(blockAlign.toShort())
            putShort(BITS_PER_SAMPLE.toShort())
            put("data".toByteArray(Charsets.US_ASCII))
            putInt(totalAudioLen.toInt())
        }.array()
    }

    private data class WaveHeader(
        val sampleRate: Int,
        val channelCount: Int,
        val bitsPerSample: Int,
        val dataOffset: Long,
        val dataSize: Long,
    )

    private fun readWaveHeader(file: File): WaveHeader {
        FileInputStream(file).use { input ->
            val header = ByteArray(44)
            if (input.read(header) != header.size) {
                throw IOException("wav header is too short")
            }
            val buffer = ByteBuffer.wrap(header).order(ByteOrder.LITTLE_ENDIAN)
            val riff = String(header.copyOfRange(0, 4), Charsets.US_ASCII)
            val wave = String(header.copyOfRange(8, 12), Charsets.US_ASCII)
            if (riff != "RIFF" || wave != "WAVE") {
                throw IOException("not a RIFF/WAVE file")
            }
            val channelCount = buffer.getShort(22).toInt()
            val sampleRate = buffer.getInt(24)
            val bitsPerSample = buffer.getShort(34).toInt()

            var offset = 12L
            FileInputStream(file).channel.use { channel ->
                val chunkHeader = ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN)
                while (offset + 8 <= file.length()) {
                    chunkHeader.clear()
                    channel.position(offset)
                    if (channel.read(chunkHeader) != 8) {
                        break
                    }
                    chunkHeader.flip()
                    val chunkIdBytes = ByteArray(4)
                    chunkHeader.get(chunkIdBytes)
                    val chunkId = String(chunkIdBytes, Charsets.US_ASCII)
                    val chunkSize = chunkHeader.getInt().toLong() and 0xffffffffL
                    if (chunkId == "data") {
                        return WaveHeader(
                            sampleRate = sampleRate,
                            channelCount = channelCount,
                            bitsPerSample = bitsPerSample,
                            dataOffset = offset + 8,
                            dataSize = chunkSize,
                        )
                    }
                    offset += 8 + chunkSize + (chunkSize % 2)
                }
            }
        }
        throw IOException("wav data chunk not found")
    }

    private fun encodePcmWaveToAacM4a(
        wavFile: File,
        header: WaveHeader,
        outputFile: File,
        bitrate: Int,
    ) {
        if (header.bitsPerSample != 16) {
            throw IOException("only 16-bit PCM wav is supported")
        }
        val mime = MediaFormat.MIMETYPE_AUDIO_AAC
        val format = MediaFormat.createAudioFormat(
            mime,
            header.sampleRate,
            header.channelCount,
        ).apply {
            setInteger(
                MediaFormat.KEY_AAC_PROFILE,
                MediaCodecInfo.CodecProfileLevel.AACObjectLC,
            )
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_MAX_INPUT_SIZE, 4096)
        }

        val codec = MediaCodec.createEncoderByType(mime)
        val muxer = MediaMuxer(
            outputFile.absolutePath,
            MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4,
        )
        var muxerStarted = false
        var trackIndex = -1
        var inputDone = false
        var outputDone = false
        var bytesRead = 0L
        var frameCount = 0L
        val bufferInfo = MediaCodec.BufferInfo()

        try {
            codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            codec.start()
            FileInputStream(wavFile).channel.use { channel ->
                channel.position(header.dataOffset)
                while (!outputDone) {
                    if (!inputDone) {
                        val inputIndex = codec.dequeueInputBuffer(10_000)
                        if (inputIndex >= 0) {
                            val inputBuffer = codec.getInputBuffer(inputIndex)
                                ?: throw IOException("encoder input buffer missing")
                            inputBuffer.clear()
                            val remaining = header.dataSize - bytesRead
                            if (remaining <= 0) {
                                codec.queueInputBuffer(
                                    inputIndex,
                                    0,
                                    0,
                                    frameCount * 1_000_000L / header.sampleRate,
                                    MediaCodec.BUFFER_FLAG_END_OF_STREAM,
                                )
                                inputDone = true
                            } else {
                                val bytesToRead = minOf(inputBuffer.capacity(), remaining.toInt())
                                inputBuffer.limit(bytesToRead)
                                val read = channel.read(inputBuffer)
                                if (read <= 0) {
                                    codec.queueInputBuffer(
                                        inputIndex,
                                        0,
                                        0,
                                        frameCount * 1_000_000L / header.sampleRate,
                                        MediaCodec.BUFFER_FLAG_END_OF_STREAM,
                                    )
                                    inputDone = true
                                } else {
                                    val presentationTimeUs =
                                        frameCount * 1_000_000L / header.sampleRate
                                    codec.queueInputBuffer(
                                        inputIndex,
                                        0,
                                        read,
                                        presentationTimeUs,
                                        0,
                                    )
                                    bytesRead += read.toLong()
                                    frameCount += read / (header.channelCount * 2)
                                }
                            }
                        }
                    }

                    val outputIndex = codec.dequeueOutputBuffer(bufferInfo, 10_000)
                    when {
                        outputIndex == MediaCodec.INFO_TRY_AGAIN_LATER -> Unit
                        outputIndex == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                            if (muxerStarted) {
                                throw IOException("encoder output format changed twice")
                            }
                            trackIndex = muxer.addTrack(codec.outputFormat)
                            muxer.start()
                            muxerStarted = true
                        }
                        outputIndex >= 0 -> {
                            val outputBuffer = codec.getOutputBuffer(outputIndex)
                                ?: throw IOException("encoder output buffer missing")
                            if (bufferInfo.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
                                bufferInfo.size = 0
                            }
                            if (bufferInfo.size > 0) {
                                if (!muxerStarted) {
                                    throw IOException("muxer has not started")
                                }
                                outputBuffer.position(bufferInfo.offset)
                                outputBuffer.limit(bufferInfo.offset + bufferInfo.size)
                                muxer.writeSampleData(trackIndex, outputBuffer, bufferInfo)
                            }
                            outputDone =
                                bufferInfo.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0
                            codec.releaseOutputBuffer(outputIndex, false)
                        }
                    }
                }
            }
        } finally {
            try {
                codec.stop()
            } catch (_: Exception) {
            }
            codec.release()
            if (muxerStarted) {
                try {
                    muxer.stop()
                } catch (_: Exception) {
                }
            }
            muxer.release()
        }
    }
}
