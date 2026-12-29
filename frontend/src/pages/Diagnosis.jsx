import { useEffect, useState } from 'react'
import { AlertCircle, Loader2, ScanSearch } from 'lucide-react'
import cardDiagnoseImg from '../assets/card-diagnose.png'
import { useLanguage } from '../contexts/LanguageContext'
import { analyzeCrop } from '../services/diagnosisService'
import { addReportFromDiagnosis } from '../services/reportService'
import ImageUploader from '../components/upload/ImageUploader'
import ImagePreview from '../components/upload/ImagePreview'
import CropSelector from '../components/upload/CropSelector'
import SymptomForm from '../components/diagnosis/SymptomForm'
import DiagnosisResult from '../components/diagnosis/DiagnosisResult'
import { useToast } from '../components/common/Toast'

const DEMO_IMAGES = [
  {
    filename: 'chilli_anthracnose.jpg',
    label: { en: 'Chilli — Anthracnose', te: 'మిర్చి — ఆంథ్రాక్నోస్' },
  },
  {
    filename: 'chilli_leaf_curl.jpg',
    label: { en: 'Chilli — Leaf Curl', te: 'మిర్చి — ఆకు ముడత' },
  },
  {
    filename: 'cotton_bacterial_blight.jpg',
    label: { en: 'Cotton — Bacterial Blight', te: 'పత్తి — బ్యాక్టీరియల్ బ్లైట్' },
  },
  {
    filename: 'tomato_early_blight.jpg',
    label: { en: 'Tomato — Early Blight', te: 'టమాటా — ఎర్లీ బ్లైట్' },
  },
]

export default function Diagnosis() {
  const { language, t } = useLanguage()
  const { showToast } = useToast()

  const [imageFile, setImageFile] = useState(null)
  const [previewUrl, setPreviewUrl] = useState('')
  const [cropType, setCropType] = useState('Rice')
  const [symptoms, setSymptoms] = useState('')
  const [isAnalyzing, setIsAnalyzing] = useState(false)
  const [loadingDemo, setLoadingDemo] = useState('')
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)

  useEffect(() => {
    if (!imageFile) {
      setPreviewUrl('')
      return undefined
    }
    const url = URL.createObjectURL(imageFile)
    setPreviewUrl(url)
    return () => URL.revokeObjectURL(url)
  }, [imageFile])

  const handleImageSelect = (file) => {
    setImageFile(file)
    setError('')
    setResult(null)
  }

  const handleSelectDemoImage = async (demo) => {
    if (isAnalyzing || loadingDemo) return
    setLoadingDemo(demo.filename)
    setError('')
    try {
      const response = await fetch(`/demo-images/${demo.filename}`)
      if (!response.ok) {
        throw new Error(`Failed to load demo image (${response.status}).`)
      }
      const blob = await response.blob()
      const file = new File([blob], demo.filename, {
        type: blob.type || 'image/jpeg',
      })
      handleImageSelect(file)
    } catch (err) {
      const message =
        language === 'te'
          ? 'డెమో ఫోటోను లోడ్ చేయలేకపోయాము. దయచేసి మళ్లీ ప్రయత్నించండి.'
          : err.message || 'Unable to load demo image. Please try again.'
      setError(message)
      showToast(message, 'error')
    } finally {
      setLoadingDemo('')
    }
  }

  const handleAnalyze = async () => {
    setError('')
    if (!imageFile) {
      setError(
        language === 'te'
          ? 'దయచేసి ముందుగా పంట ఫోటోను అప్‌లోడ్ చేయండి.'
          : 'Please upload a crop image before clicking Analyze Crop.'
      )
      return
    }

    setIsAnalyzing(true)
    try {
      const analysis = await analyzeCrop({
        imageFile,
        cropType,
        symptoms,
        language,
      })
      setResult(analysis)
      addReportFromDiagnosis(analysis)
      showToast(
        language === 'te'
          ? 'విశ్లేషణ పూర్తయింది మరియు నివేదిక సేవ్ చేయబడింది.'
          : 'Analysis complete and saved to Reports.',
        'success'
      )
    } catch (err) {
      const message = err.message || 'Failed to analyze crop image.'
      setError(message)
      showToast(message, 'error')
    } finally {
      setIsAnalyzing(false)
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-gray-900">{t.diagnosis.title}</h1>
        <p className="mt-1 text-sm text-gray-600">{t.diagnosis.subtitle}</p>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6 items-start">
        {/* Left column: Upload & Form */}
        <section className="rounded-2xl border border-[#E6E2D3] bg-white/90 backdrop-blur-sm shadow-xs p-5 sm:p-6 space-y-5">
          <div>
            <h2 className="text-sm font-semibold text-gray-900 mb-2">{t.diagnosis.uploadLabel}</h2>
            {!imageFile ? (
              <ImageUploader
                onImageSelect={handleImageSelect}
                disabled={isAnalyzing}
              />
            ) : (
              <ImagePreview
                file={imageFile}
                previewUrl={previewUrl}
                onRemove={() => {
                  setImageFile(null)
                  setResult(null)
                }}
                disabled={isAnalyzing}
              />
            )}

            {/* Try a Demo Image */}
            <div className="mt-4 pt-3.5 border-t border-[#E6E2D3]">
              <p className="text-xs font-semibold text-gray-600 mb-2.5">
                {language === 'te' ? 'డెమో ఫోటోను ప్రయత్నించండి' : 'Try a Demo Image'}
              </p>
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                {DEMO_IMAGES.map((demo) => {
                  const isSelected = imageFile?.name === demo.filename
                  const isLoadingThis = loadingDemo === demo.filename
                  return (
                    <button
                      key={demo.filename}
                      type="button"
                      onClick={() => handleSelectDemoImage(demo)}
                      disabled={isAnalyzing || Boolean(loadingDemo)}
                      className={`group rounded-xl border p-1.5 text-left transition-all duration-150 cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed ${
                        isSelected
                          ? 'border-[#1B4332] bg-[#E9F2EC]/70 ring-1 ring-[#1B4332]/25'
                          : 'border-[#E6E2D3] bg-[#FAFAF5] hover:border-[#1B4332]/50 hover:bg-[#E9F2EC]/40'
                      }`}
                    >
                      <div className="relative aspect-[4/3] w-full overflow-hidden rounded-lg bg-[#E6E2D3]/40">
                        <img
                          src={`/demo-images/${demo.filename}`}
                          alt={demo.label[language] || demo.label.en}
                          loading="lazy"
                          className="h-full w-full object-cover transition-transform duration-150 group-hover:scale-105"
                        />
                        {isLoadingThis && (
                          <div className="absolute inset-0 flex items-center justify-center bg-black/35">
                            <Loader2 className="h-4 w-4 animate-spin text-white" />
                          </div>
                        )}
                      </div>
                      <span className="mt-1.5 block text-[11px] font-medium leading-tight text-gray-700 group-hover:text-[#143A26] line-clamp-2">
                        {demo.label[language] || demo.label.en}
                      </span>
                    </button>
                  )
                })}
              </div>
            </div>
          </div>

          <CropSelector value={cropType} onChange={setCropType} disabled={isAnalyzing} />

          <SymptomForm value={symptoms} onChange={setSymptoms} disabled={isAnalyzing} />

          {error && (
            <div className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs sm:text-sm font-medium text-red-800">
              <AlertCircle className="h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <button
            type="button"
            onClick={handleAnalyze}
            disabled={isAnalyzing}
            className="w-full h-12 inline-flex items-center justify-center gap-2 rounded-xl bg-[#1B4332] text-sm sm:text-base font-semibold text-white hover:bg-[#143326] transition-colors duration-150 cursor-pointer disabled:opacity-60"
          >
            {isAnalyzing ? (
              <>
                <Loader2 className="h-5 w-5 animate-spin" />
                {t.diagnosis.analyzing}
              </>
            ) : (
              <>
                <ScanSearch className="h-5 w-5" />
                {t.diagnosis.analyzeBtn}
              </>
            )}
          </button>
        </section>

        {/* Right column: Result / Empty State */}
        <section>
          {isAnalyzing ? (
            <div className="rounded-2xl border border-[#E6E2D3] bg-white/90 backdrop-blur-sm shadow-xs p-10 text-center space-y-3">
              <Loader2 className="h-10 w-10 text-[#1B4332] animate-spin mx-auto" />
              <h2 className="text-base font-bold text-gray-900">{t.diagnosis.analyzing}</h2>
              <p className="text-sm text-gray-600">{t.diagnosis.analyzingDesc}</p>
            </div>
          ) : result ? (
            <div className="space-y-3">
              {result.language && result.language !== language && (
                <div className="flex items-start gap-2 rounded-xl border border-[#F3DFA6] bg-[#FEF6E0] px-4 py-2.5 text-xs sm:text-sm font-medium text-[#92400E]">
                  <AlertCircle className="h-4 w-4 shrink-0 mt-0.5 text-[#D97706]" />
                  <span>
                    {language === 'te'
                      ? 'ఈ ఫలితం ఇంగ్లీష్‌లో చూపబడుతోంది. తెలుగులో విశ్లేషణ పొందడానికి "పంటను విశ్లేషించండి" బటన్‌ను మళ్లీ క్లిక్ చేయండి.'
                      : 'This result is shown in Telugu. Click "Analyze Crop" again to regenerate the analysis in English.'}
                  </span>
                </div>
              )}
              <DiagnosisResult result={result} previewUrl={previewUrl} />
            </div>
          ) : (
            <div className="rounded-2xl border border-dashed border-[#C5BEA5] bg-white/90 backdrop-blur-sm p-10 sm:p-12 text-center">
              <img
                src={cardDiagnoseImg}
                alt={t.diagnosis.emptyTitle}
                className="w-32 h-32 object-contain mx-auto mb-4"
              />
              <h2 className="text-base font-bold text-gray-900">{t.diagnosis.emptyTitle}</h2>
              <p className="mt-1.5 text-sm text-gray-600 max-w-sm mx-auto leading-relaxed">
                {t.diagnosis.emptyDesc}
              </p>
            </div>
          )}
        </section>
      </div>
    </div>
  )
}
