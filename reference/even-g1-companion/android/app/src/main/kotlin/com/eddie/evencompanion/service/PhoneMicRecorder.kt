package com.eddie.evencompanion.service

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.media.AudioDeviceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Process
import androidx.core.content.ContextCompat
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.concurrent.thread

object PhoneMicRecorder {
    private const val SAMPLE_RATE = 16000
    private const val CHANNEL_COUNT = 1
    private const val BITS_PER_SAMPLE = 16
    private const val BYTES_PER_SAMPLE_FRAME = CHANNEL_COUNT * BITS_PER_SAMPLE / 8
    private const val DEFAULT_MIN_DURATION_MS = 900L
    private const val DEFAULT_MAX_DURATION_MS = 10_000L
    private const val DEFAULT_NO_SPEECH_TIMEOUT_MS = 2_500L
    private const val DEFAULT_SILENCE_AFTER_SPEECH_MS = 700L
    private const val DEFAULT_SPEECH_THRESHOLD_DBFS = -45.0
    private const val DEFAULT_MIN_SPEECH_FRAMES = 4

    private lateinit var appContext: Context
    private var audioRecord: AudioRecord? = null
    private var pcmTempFile: File? = null
    private var pcmStream: FileOutputStream? = null
    private var recordingThread: Thread? = null
    private var recordingStartedAtMs: Long = 0L
    private var pcmBytesWritten: Long = 0L
    private var endpointConfig = EndpointConfig()
    private var totalFramesAnalyzed = 0
    private var speechFramesAnalyzed = 0
    private var hasDetectedSpeech = false
    private var endpointReached = false
    private var endpointReason = "recording"
    private var lastSpeechAtMs = 0L
    private var peakDbfs = -120.0
    private var lastRmsDbfs = -120.0

    @Volatile
    var isRecording: Boolean = false
        private set

    fun init(context: Context) {
        appContext = context.applicationContext
    }

    @Synchronized
    fun start(options: Map<*, *>? = null): Map<String, Any> {
        if (::appContext.isInitialized.not()) {
            return mapOf("success" to false, "error" to "appContext not initialized")
        }
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.RECORD_AUDIO) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            return mapOf("success" to false, "error" to "RECORD_AUDIO permission not granted")
        }
        if (isRecording) {
            return mapOf("success" to true, "alreadyRecording" to true)
        }

        val minBuffer = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuffer <= 0) {
            return mapOf("success" to false, "error" to "invalid AudioRecord min buffer")
        }
        val bufferSize = minBuffer.coerceAtLeast(SAMPLE_RATE * BYTES_PER_SAMPLE_FRAME / 2)
        val readBufferSize = (SAMPLE_RATE * BYTES_PER_SAMPLE_FRAME / 20)
            .coerceAtLeast(BYTES_PER_SAMPLE_FRAME)
        val recorder = AudioRecord(
            MediaRecorder.AudioSource.MIC,
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufferSize,
        )
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            return mapOf("success" to false, "error" to "AudioRecord did not initialize")
        }
        val preferredMicResult = preferBuiltInMic(recorder)
        endpointConfig = EndpointConfig.from(options)

        val captureDir = File(appContext.cacheDir, "phone-mic-temp").apply { mkdirs() }
        val pcmFile = File(captureDir, "phone_mic_tmp.pcm")
        val stream = FileOutputStream(pcmFile, false)
        audioRecord = recorder
        pcmTempFile = pcmFile
        pcmStream = stream
        recordingStartedAtMs = System.currentTimeMillis()
        pcmBytesWritten = 0L
        totalFramesAnalyzed = 0
        speechFramesAnalyzed = 0
        hasDetectedSpeech = false
        endpointReached = false
        endpointReason = "recording"
        lastSpeechAtMs = 0L
        peakDbfs = -120.0
        lastRmsDbfs = -120.0
        isRecording = true

        try {
            recorder.startRecording()
        } catch (e: Exception) {
            cleanupAfterStop(deleteTemp = true)
            recorder.release()
            return mapOf("success" to false, "error" to (e.message ?: "startRecording failed"))
        }

        recordingThread = thread(name = "ContextPhoneMicRecorder") {
            Process.setThreadPriority(Process.THREAD_PRIORITY_AUDIO)
            val buffer = ByteArray(readBufferSize)
            while (isRecording) {
                val read = recorder.read(buffer, 0, buffer.size)
                if (read > 0) {
                    if (!isRecording) {
                        break
                    }
                    synchronized(this) {
                        if (!isRecording) {
                            return@thread
                        }
                        pcmStream?.write(buffer, 0, read)
                        pcmBytesWritten += read.toLong()
                        updateEndpointStateLocked(buffer, read)
                    }
                }
            }
        }

        android.util.Log.i("ContextScout", "Phone mic recorder started source=MIC preferredBuiltInMic=$preferredMicResult")
        return mapOf("success" to true)
    }

    @Synchronized
    fun stopToTemp(): Map<String, Any> {
        if (!isRecording) {
            return mapOf("success" to false, "error" to "not recording")
        }
        val durationMs = System.currentTimeMillis() - recordingStartedAtMs
        val recorder = audioRecord
        isRecording = false
        try {
            recorder?.stop()
        } catch (_: Exception) {
        }
        recordingThread?.join(1000)
        pcmStream?.flush()
        pcmStream?.close()
        pcmStream = null
        recorder?.release()
        audioRecord = null
        recordingThread = null

        val pcmFile = pcmTempFile ?: return mapOf("success" to false, "error" to "missing pcm temp")
        val tempDir = File(appContext.cacheDir, "chat-temp").apply { mkdirs() }
        val fileName = "phone_mic_${
            SimpleDateFormat("yyyyMMdd_HHmmss", Locale.UK).format(Date())
        }.wav"
        val wavFile = File(tempDir, fileName)

        return try {
            FileOutputStream(wavFile, false).use { output ->
                writeWaveFile(pcmFile, output)
            }
            pcmFile.delete()
            pcmTempFile = null
            android.util.Log.i(
                "ContextScout",
                "Phone mic recorder stopped pcmBytes=$pcmBytesWritten endpoint=$endpointReason speech=$hasDetectedSpeech frames=$speechFramesAnalyzed/$totalFramesAnalyzed",
            )
            mapOf(
                "success" to true,
                "localPath" to wavFile.absolutePath,
                "fileName" to fileName,
                "pcmBytes" to pcmBytesWritten,
                "durationMs" to durationMs,
                "endpointReason" to endpointReason,
                "hasSpeech" to hasDetectedSpeech,
                "speechFrames" to speechFramesAnalyzed,
                "totalFrames" to totalFramesAnalyzed,
                "lastRmsDbfs" to lastRmsDbfs,
                "peakDbfs" to peakDbfs,
            )
        } catch (e: Exception) {
            wavFile.delete()
            cleanupAfterStop(deleteTemp = true)
            mapOf("success" to false, "error" to (e.message ?: "phone mic wav write failed"))
        }
    }

    @Synchronized
    fun cancel() {
        isRecording = false
        try {
            audioRecord?.stop()
        } catch (_: Exception) {
        }
        recordingThread?.join(500)
        audioRecord?.release()
        cleanupAfterStop(deleteTemp = true)
        android.util.Log.i("ContextScout", "Phone mic recorder cancelled")
    }

    @Synchronized
    fun state(): Map<String, Any> {
        val elapsedMs = if (recordingStartedAtMs > 0L) {
            System.currentTimeMillis() - recordingStartedAtMs
        } else {
            0L
        }
        return mapOf(
            "isRecording" to isRecording,
            "elapsedMs" to elapsedMs,
            "pcmBytes" to pcmBytesWritten,
            "endpointReached" to endpointReached,
            "endpointReason" to endpointReason,
            "hasSpeech" to hasDetectedSpeech,
            "speechFrames" to speechFramesAnalyzed,
            "totalFrames" to totalFramesAnalyzed,
            "lastRmsDbfs" to lastRmsDbfs,
            "peakDbfs" to peakDbfs,
        )
    }

    private fun cleanupAfterStop(deleteTemp: Boolean) {
        try {
            pcmStream?.flush()
            pcmStream?.close()
        } catch (_: Exception) {
        }
        pcmStream = null
        audioRecord = null
        recordingThread = null
        if (deleteTemp) {
            pcmTempFile?.delete()
        }
        pcmTempFile = null
        recordingStartedAtMs = 0L
        pcmBytesWritten = 0L
        endpointConfig = EndpointConfig()
        totalFramesAnalyzed = 0
        speechFramesAnalyzed = 0
        hasDetectedSpeech = false
        endpointReached = false
        endpointReason = "idle"
        lastSpeechAtMs = 0L
        peakDbfs = -120.0
        lastRmsDbfs = -120.0
    }

    private fun updateEndpointStateLocked(buffer: ByteArray, read: Int) {
        val now = System.currentTimeMillis()
        val elapsedMs = now - recordingStartedAtMs
        val rms = rmsDbfs(buffer, read)
        lastRmsDbfs = rms
        peakDbfs = maxOf(peakDbfs, peakDbfs(buffer, read))
        totalFramesAnalyzed += 1
        if (rms >= endpointConfig.speechThresholdDbfs) {
            speechFramesAnalyzed += 1
            lastSpeechAtMs = now
            if (speechFramesAnalyzed >= endpointConfig.minSpeechFrames) {
                hasDetectedSpeech = true
            }
        }

        if (endpointReached || !endpointConfig.enabled) {
            return
        }
        if (elapsedMs >= endpointConfig.maxDurationMs) {
            endpointReached = true
            endpointReason = "max_duration"
            return
        }
        if (!hasDetectedSpeech && elapsedMs >= endpointConfig.noSpeechTimeoutMs) {
            endpointReached = true
            endpointReason = "no_speech"
            return
        }
        if (hasDetectedSpeech &&
            elapsedMs >= endpointConfig.minDurationMs &&
            now - lastSpeechAtMs >= endpointConfig.silenceAfterSpeechMs
        ) {
            endpointReached = true
            endpointReason = "speech_ended"
        }
    }

    private fun rmsDbfs(buffer: ByteArray, read: Int): Double {
        var sumSquares = 0.0
        var samples = 0
        var index = 0
        while (index + 1 < read) {
            val sample = ((buffer[index + 1].toInt() shl 8) or
                (buffer[index].toInt() and 0xff)).toShort().toInt()
            val normalized = sample / 32768.0
            sumSquares += normalized * normalized
            samples += 1
            index += 2
        }
        if (samples == 0 || sumSquares <= 0.0) {
            return -120.0
        }
        return 20.0 * kotlin.math.log10(kotlin.math.sqrt(sumSquares / samples).coerceAtLeast(1e-6))
    }

    private fun peakDbfs(buffer: ByteArray, read: Int): Double {
        var peak = 0
        var index = 0
        while (index + 1 < read) {
            val sample = ((buffer[index + 1].toInt() shl 8) or
                (buffer[index].toInt() and 0xff)).toShort().toInt()
            peak = maxOf(peak, kotlin.math.abs(sample))
            index += 2
        }
        if (peak <= 0) {
            return -120.0
        }
        return 20.0 * kotlin.math.log10((peak / 32768.0).coerceAtLeast(1e-6))
    }

    private fun writeWaveFile(pcmFile: File, output: OutputStream) {
        val totalAudioLen = pcmFile.length() - (pcmFile.length() % BYTES_PER_SAMPLE_FRAME)
        output.write(buildWaveHeader(totalAudioLen))
        FileInputStream(pcmFile).use { input ->
            val buffer = ByteArray(8192)
            var remaining = totalAudioLen
            while (remaining > 0) {
                val read = input.read(buffer, 0, minOf(buffer.size.toLong(), remaining).toInt())
                if (read <= 0) break
                output.write(buffer, 0, read)
                remaining -= read.toLong()
            }
        }
        if (output is FileOutputStream) {
            output.fd.sync()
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

    private fun preferBuiltInMic(recorder: AudioRecord): Boolean {
        val audioManager = appContext.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
            ?: return false
        val builtInMic = audioManager.getDevices(AudioManager.GET_DEVICES_INPUTS).firstOrNull {
            it.type == AudioDeviceInfo.TYPE_BUILTIN_MIC
        } ?: return false
        return try {
            recorder.preferredDevice = builtInMic
            recorder.preferredDevice?.id == builtInMic.id
        } catch (_: Exception) {
            false
        }
    }

    private data class EndpointConfig(
        val enabled: Boolean = true,
        val minDurationMs: Long = DEFAULT_MIN_DURATION_MS,
        val maxDurationMs: Long = DEFAULT_MAX_DURATION_MS,
        val noSpeechTimeoutMs: Long = DEFAULT_NO_SPEECH_TIMEOUT_MS,
        val silenceAfterSpeechMs: Long = DEFAULT_SILENCE_AFTER_SPEECH_MS,
        val speechThresholdDbfs: Double = DEFAULT_SPEECH_THRESHOLD_DBFS,
        val minSpeechFrames: Int = DEFAULT_MIN_SPEECH_FRAMES,
    ) {
        companion object {
            fun from(options: Map<*, *>?): EndpointConfig {
                if (options == null) {
                    return EndpointConfig()
                }
                return EndpointConfig(
                    enabled = options["endpointing"] as? Boolean ?: true,
                    minDurationMs = (options["minDurationMs"] as? Number)?.toLong()
                        ?: DEFAULT_MIN_DURATION_MS,
                    maxDurationMs = (options["maxDurationMs"] as? Number)?.toLong()
                        ?: DEFAULT_MAX_DURATION_MS,
                    noSpeechTimeoutMs = (options["noSpeechTimeoutMs"] as? Number)?.toLong()
                        ?: DEFAULT_NO_SPEECH_TIMEOUT_MS,
                    silenceAfterSpeechMs = (options["silenceAfterSpeechMs"] as? Number)?.toLong()
                        ?: DEFAULT_SILENCE_AFTER_SPEECH_MS,
                    speechThresholdDbfs = (options["speechThresholdDbfs"] as? Number)?.toDouble()
                        ?: DEFAULT_SPEECH_THRESHOLD_DBFS,
                    minSpeechFrames = (options["minSpeechFrames"] as? Number)?.toInt()
                        ?: DEFAULT_MIN_SPEECH_FRAMES,
                )
            }
        }
    }
}
